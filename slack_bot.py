"""
slack_bot.py - Slack Socket Mode bot for Prime Time Properties.

Connects customers in Slack (@mentions in channels and DMs) to Gemini,
fetching all property tools exclusively from the running Desk Server over HTTP.

How to run:
    Terminal 1: uv run python desk_server.py --http
    Terminal 2: uv run python slack_bot.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from google import genai
from google.genai import types
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from brain import build_system_instruction, call_gemini_with_retry, clean_reply
import chat_log
import customer_memory
import durable
import followups
import guards
import ai_usage

HISTORY_TTL_SECONDS = 48 * 3600
EVENT_CLAIM_TTL_SECONDS = 7 * 86400

DESK_SERVER_URL = os.getenv("DESK_SERVER_URL", "http://127.0.0.1:8765/mcp")
GEMINI_MODEL = "gemini-3.1-flash-lite"
MAX_MESSAGE_CHARS = 1000
MAX_TOOL_TURNS = 5
MAX_HISTORY_MESSAGES = 20
SERVICE_BUSY_REPLY = "Service is busy, please try again soon"
ALLOWED_CUSTOMER_TOOLS = {
    "desk_search_properties",
    "desk_find_free_slots",
    "desk_book_viewing",
    "desk_find_my_bookings",
    "desk_cancel_viewing",
    "desk_reschedule_viewing",
    "desk_search_faq",
}
MUTATING_CUSTOMER_TOOLS = {
    "desk_book_viewing",
    "desk_cancel_viewing",
    "desk_reschedule_viewing",
}
_YES_CONFIRM_RE = re.compile(
    r"^(?:yes|y|yeah|yep|yup|confirm|confirmed|ok|okay|sure|haan|han|hanji|haan\s*ji|ji|theek\s*hai|thik\s*hai|kar\s*do|kardo)[!.?\s]*$",
    re.IGNORECASE,
)
_NO_CONFIRM_RE = re.compile(
    r"^(?:no|n|nope|nah|cancel|stop|dont|don't|nahi|naheen|nai|mat\s*karo|rehne\s*do|chhor\s*do)[!.?\s]*$",
    re.IGNORECASE,
)


def _describe_pending_slack_action(tool_name: str, args: Dict[str, Any]) -> str:
    """Format a plain-text YES/NO confirmation prompt for a mutating Slack tool."""
    if tool_name == "desk_book_viewing":
        lines = [
            "Please confirm your booking:",
            "Action: Book viewing",
            f"Property: Property {args.get('property_id', '')}",
            f"Customer: {args.get('customer_name', '')}",
            f"Time: {args.get('viewing_time', '')}",
        ]
    elif tool_name == "desk_reschedule_viewing":
        lines = [
            "Please confirm your reschedule:",
            "Action: Reschedule viewing",
            f"Booking ID: {args.get('booking_id', '')}",
            f"Customer: {args.get('customer_name', '')}",
            f"New time: {args.get('new_time', '')}",
        ]
        if args.get("different_agent"):
            lines.append("Agent change: Different agent")
    elif tool_name == "desk_cancel_viewing":
        lines = [
            "Please confirm your cancellation:",
            "Action: Cancel viewing",
            f"Booking ID: {args.get('booking_id', '')}",
            f"Customer: {args.get('customer_name', '')}",
        ]
    else:
        lines = [f"Please confirm action: {tool_name}"]
    lines.append("")
    lines.append("Reply YES to confirm or NO to cancel.")
    return "\n".join(lines)


def _format_confirmed_slack_reply(tool_name: str, tool_result: Dict[str, Any]) -> str:
    """Build a plain-text customer reply after an approved mutating MCP call."""
    msg = str(tool_result.get("message") or "").strip()
    if tool_result.get("status") == "success" and tool_name == "desk_book_viewing":
        bid = str(tool_result.get("booking_id") or "").strip()
        if bid and bid not in msg:
            extra = f"Booking ID: {bid} (please keep this to cancel or reschedule)."
            msg = f"{msg} {extra}".strip()
    return msg or "Your request has been completed."

_JSON_TYPE_TO_GEMINI = {
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}


class DeskServerUnavailableError(RuntimeError):
    """Raised when Desk Server is unreachable or rejects the bearer token."""


def _flatten_exception_text(exc: BaseException) -> str:
    """Recursively collect messages from nested ExceptionGroups without secrets."""
    parts = [f"{type(exc).__name__}: {exc}"]
    for sub in getattr(exc, "exceptions", ()) or ():
        parts.append(_flatten_exception_text(sub))
    return " | ".join(parts)


def _json_schema_to_gemini_schema(schema: Dict[str, Any]) -> types.Schema:
    """Convert an MCP tool JSON Schema dictionary into a google-genai Schema."""
    if not isinstance(schema, dict):
        return types.Schema(type="STRING")

    nullable = False
    resolved = schema

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        non_null_branches = []
        for branch in schema["anyOf"]:
            if isinstance(branch, dict) and branch.get("type") == "null":
                nullable = True
            elif isinstance(branch, dict):
                non_null_branches.append(branch)
        if non_null_branches:
            resolved = dict(non_null_branches[0])
            if "description" in schema and "description" not in resolved:
                resolved["description"] = schema["description"]

    raw_type = str(resolved.get("type", "object" if "properties" in resolved else "string")).lower()
    gemini_type = _JSON_TYPE_TO_GEMINI.get(raw_type, "STRING")

    kwargs: Dict[str, Any] = {"type": gemini_type}
    if nullable:
        kwargs["nullable"] = True
    if resolved.get("description"):
        kwargs["description"] = str(resolved["description"])
    if isinstance(resolved.get("enum"), list):
        kwargs["enum"] = [str(v) for v in resolved["enum"]]

    if gemini_type == "OBJECT":
        raw_props = resolved.get("properties") or {}
        if isinstance(raw_props, dict):
            kwargs["properties"] = {
                str(k): _json_schema_to_gemini_schema(v)
                for k, v in raw_props.items()
                if isinstance(v, dict)
            }
        raw_required = resolved.get("required")
        if isinstance(raw_required, list) and raw_required:
            kwargs["required"] = [str(r) for r in raw_required]
    elif gemini_type == "ARRAY":
        raw_items = resolved.get("items")
        if isinstance(raw_items, dict):
            kwargs["items"] = _json_schema_to_gemini_schema(raw_items)

    return types.Schema(**kwargs)


def _mcp_tool_to_declaration(tool: Any) -> types.FunctionDeclaration:
    """Convert an MCP Tool definition to a Gemini FunctionDeclaration."""
    name = str(getattr(tool, "name", "")).strip()
    description = str(getattr(tool, "description", "") or "").strip()
    raw_schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    parameters = _json_schema_to_gemini_schema(raw_schema)
    return types.FunctionDeclaration(
        name=name,
        description=description,
        parameters=parameters,
    )


def _extract_mcp_result(result: Any) -> Dict[str, Any]:
    """Extract a clean dictionary payload from an MCP CallToolResult."""
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        inner = sc.get("result")
        if isinstance(inner, dict):
            return inner
        return dict(sc)

    parts: List[str] = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    combined = "\n".join(parts).strip()

    if combined:
        try:
            parsed = json.loads(combined)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        return {
            "status": "error" if getattr(result, "is_error", False) else "success",
            "message": combined,
        }

    return {
        "status": "error" if getattr(result, "is_error", False) else "success",
        "message": "Tool call completed.",
    }


async def _fetch_mcp_tools_async(url: str, token: str) -> List[types.FunctionDeclaration]:
    """Connect to Desk Server over Streamable HTTP and return Gemini FunctionDeclarations."""
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with create_mcp_http_client(headers=headers) as http_client:
            async with streamable_http_client(url, http_client=http_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_resp = await session.list_tools()
                    return [_mcp_tool_to_declaration(t) for t in tools_resp.tools]
    except BaseException as exc:
        raise DeskServerUnavailableError(
            f"Unable to reach Desk Server or authenticate at {url}: {_flatten_exception_text(exc)}"
        ) from exc


async def _call_mcp_tool_async(
    url: str,
    token: str,
    tool_name: str,
    arguments: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute one tool call on Desk Server over Streamable HTTP."""
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with create_mcp_http_client(headers=headers) as http_client:
            async with streamable_http_client(url, http_client=http_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(tool_name, arguments)
                    return _extract_mcp_result(result)
    except BaseException as exc:
        raise DeskServerUnavailableError(
            f"Desk Server tool call '{tool_name}' failed: {_flatten_exception_text(exc)}"
        ) from exc


def _trim_history(contents: List[types.Content], limit: int = MAX_HISTORY_MESSAGES) -> List[types.Content]:
    """Cap conversation history to the last `limit` items starting on a user message."""
    if len(contents) <= limit:
        trimmed = list(contents)
    else:
        trimmed = list(contents[-limit:])
    while trimmed and getattr(trimmed[0], "role", None) != "user":
        trimmed.pop(0)
    return trimmed


def _extract_gemini_text(response: Any) -> str:
    """Safely extract text from a Gemini response."""
    if getattr(response, "text", None):
        return str(response.text)
    parts_text: List[str] = []
    candidates = getattr(response, "candidates", None) or []
    if candidates and getattr(candidates[0], "content", None):
        for part in getattr(candidates[0].content, "parts", None) or []:
            if getattr(part, "text", None):
                parts_text.append(str(part.text))
    return "".join(parts_text)


class SlackDeskBot:
    """Coordinates Slack events, per-thread/DM history, Gemini, and MCP tool calls."""

    def __init__(
        self,
        gemini_client: genai.Client,
        gemini_tools: List[types.Tool],
        desk_token: str,
        desk_url: str = DESK_SERVER_URL,
    ) -> None:
        self.gemini_client = gemini_client
        self.gemini_tools = gemini_tools
        self.desk_token = desk_token
        self.desk_url = desk_url
        self.histories: Dict[str, List[types.Content]] = {}
        self.persisted_histories: Dict[str, List[Dict[str, Any]]] = {}
        self.history_locks: Dict[str, threading.Lock] = {}
        self.chat_sessions: Dict[str, Tuple[str, str]] = {}
        self.chat_messages: Dict[str, List[Dict[str, Any]]] = {}
        self.customer_names: Dict[str, str] = {}
        self.pending_actions: Dict[str, Dict[str, Any]] = {}
        self.user_name_cache: Dict[str, str] = {}
        self._meta_lock = threading.Lock()
        self._seen_events: deque[str] = deque(maxlen=500)
        self._load_persisted_state()

    def _load_persisted_state(self) -> None:
        """Reload unexpired per-conversation Slack histories, chat IDs, and names from state/."""
        try:
            saved = durable.load_state("slack_conversations")
            if not isinstance(saved, dict):
                return
            cutoff = time.time() - HISTORY_TTL_SECONDS
            for conv_key, rec in saved.items():
                if not isinstance(rec, dict):
                    continue
                chat_id = str(rec.get("chat_id", "")).strip()
                started_at = str(rec.get("started_at", "")).strip()
                if chat_id and started_at:
                    self.chat_sessions[conv_key] = (chat_id, started_at)
                    chat_path = chat_log.CHAT_DIR / f"{chat_id}.json"
                    if chat_path.exists():
                        try:
                            existing = json.loads(chat_path.read_text(encoding="utf-8"))
                            reloaded_msgs = []
                            for m in existing.get("messages") or []:
                                reloaded_tools = [
                                    {
                                        "name": t.get("name", ""),
                                        "args": t.get("args") or {},
                                        "result": {"status": t.get("status", "")},
                                        "summary": t.get("summary", ""),
                                    }
                                    for t in (m.get("tools") or [])
                                ]
                                reloaded_msgs.append(
                                    {
                                        "role": m.get("role", "assistant"),
                                        "content": m.get("content", ""),
                                        "error": bool(m.get("error")),
                                        "tools": reloaded_tools,
                                    }
                                )
                            if reloaded_msgs:
                                self.chat_messages[conv_key] = reloaded_msgs
                        except Exception:
                            pass
                cname = str(rec.get("customer_name", "")).strip()
                if cname:
                    self.customer_names[conv_key] = cname
                pending = rec.get("pending_action")
                if isinstance(pending, dict) and pending.get("name") in MUTATING_CUSTOMER_TOOLS:
                    self.pending_actions[conv_key] = {
                        "name": str(pending["name"]),
                        "args": dict(pending.get("args") or {}),
                        "lang_tag": str(pending.get("lang_tag") or "english"),
                    }

                kept: List[Dict[str, Any]] = []
                for item in rec.get("history") or []:
                    if not isinstance(item, dict):
                        continue
                    try:
                        ts_val = float(item.get("ts", 0))
                    except (TypeError, ValueError):
                        continue
                    if ts_val < cutoff:
                        continue
                    role = str(item.get("role", ""))
                    text = str(item.get("text", ""))
                    if role in ("user", "model") and text:
                        kept.append({"role": role, "text": text, "ts": ts_val})

                if len(kept) > MAX_HISTORY_MESSAGES:
                    kept = kept[-MAX_HISTORY_MESSAGES:]
                while kept and kept[0]["role"] != "user":
                    kept.pop(0)

                self.persisted_histories[conv_key] = kept
                self.histories[conv_key] = [
                    types.Content(role=h["role"], parts=[types.Part.from_text(text=h["text"])])
                    for h in kept
                ]
        except Exception as exc:
            print(f"[Warning] Failed to reload Slack state: {type(exc).__name__}", file=sys.stderr)

    def _persist_conv_state(
        self,
        conv_key: str,
        *,
        add_user_text: Optional[str] = None,
        add_model_text: Optional[str] = None,
    ) -> None:
        """Persist redacted history (<=20 msgs, <=48h), chat_id, started_at, customer_name."""
        try:
            now_ts = time.time()
            cutoff = now_ts - HISTORY_TTL_SECONDS
            hist = [
                h
                for h in self.persisted_histories.get(conv_key, [])
                if float(h.get("ts", 0)) >= cutoff
            ]
            if add_user_text is not None:
                hist.append({"role": "user", "text": guards.redact(add_user_text), "ts": now_ts})
            if add_model_text is not None:
                hist.append({"role": "model", "text": str(add_model_text), "ts": now_ts})
            if len(hist) > MAX_HISTORY_MESSAGES:
                hist = hist[-MAX_HISTORY_MESSAGES:]
            while hist and hist[0]["role"] != "user":
                hist.pop(0)
            self.persisted_histories[conv_key] = hist

            chat_id, started_at = self.chat_sessions.get(conv_key, ("", ""))
            durable.save_state(
                "slack_conversations",
                conv_key,
                {
                    "chat_id": chat_id,
                    "started_at": started_at,
                    "customer_name": self.customer_names.get(conv_key, ""),
                    "history": hist,
                    "pending_action": self.pending_actions.get(conv_key),
                },
            )
        except Exception as exc:
            print(f"[Warning] Failed to persist Slack state: {type(exc).__name__}", file=sys.stderr)

    def _get_lock(self, conv_key: str) -> threading.Lock:
        with self._meta_lock:
            lock = self.history_locks.get(conv_key)
            if lock is None:
                lock = threading.Lock()
                self.history_locks[conv_key] = lock
            return lock

    def _record_and_save_slack_chat(
        self,
        conv_key: str,
        user_text: str,
        reply_text: str,
        *,
        user_id: Optional[str] = None,
        customer_name: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        had_error: bool = False,
        guard_blocked: bool = False,
        opted_out: bool = False,
    ) -> None:
        """Save Slack conversation via chat_log.save_chat with Slack metadata; never raises."""
        try:
            chat_id, started_at = self.chat_sessions.get(conv_key, ("", ""))
            if not chat_id:
                chat_id = chat_log.new_chat_id()
                started_at = datetime.now().strftime(chat_log.TIME_FORMAT)
                self.chat_sessions[conv_key] = (chat_id, started_at)

            if customer_name and str(customer_name).strip():
                self.customer_names[conv_key] = str(customer_name).strip()

            log_msgs = self.chat_messages.setdefault(conv_key, [])
            log_msgs.append({"role": "user", "content": str(user_text or ""), "error": False, "tools": []})
            log_msgs.append(
                {
                    "role": "assistant",
                    "content": str(reply_text or ""),
                    "error": bool(had_error or guard_blocked),
                    "tools": list(tools or []),
                }
            )

            chat_log.save_chat(chat_id, started_at, log_msgs)
            path = chat_log.CHAT_DIR / f"{chat_id}.json"
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                data["channel"] = "slack"
                data["contact_ref"] = str(user_id or "")
                known_name = self.customer_names.get(conv_key, "")
                if known_name and not data.get("customer_name"):
                    data["customer_name"] = known_name
                if guard_blocked:
                    data["guard_blocked"] = True
                    data["had_error"] = True
                if opted_out or followups.is_opt_out_text(user_text):
                    data["opted_out"] = True
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)

            if user_id and (opted_out or followups.is_opt_out_text(user_text)):
                followups.mark_slack_opt_out(user_id)
        except Exception as exc:
            print(f"[Warning] Failed to save Slack chat: {type(exc).__name__}", file=sys.stderr)
        finally:
            self._persist_conv_state(conv_key)

    def mark_event_seen(
        self,
        channel: str,
        ts: str,
        event_id: Optional[str] = None,
    ) -> bool:
        """Return True once per event across memory and restarts; False on duplicates."""
        keys: List[str] = []
        if channel and ts:
            keys.append(f"{channel}:{ts}")
        if event_id:
            keys.append(f"eid:{event_id}")
        if not keys:
            return True
        with self._meta_lock:
            for k in keys:
                if k in self._seen_events:
                    return False
            for k in keys:
                if not durable.claim_key("slack_events", k, ttl_seconds=EVENT_CLAIM_TTL_SECONDS):
                    return False
            for k in keys:
                self._seen_events.append(k)
            return True

    def _execute_confirmed_pending_action(
        self,
        conv_key: str,
        pending: Dict[str, Any],
        redacted_text: str,
        *,
        user_id: Optional[str],
        customer_name: Optional[str],
        lang_tag: str,
        opted_out: bool,
    ) -> str:
        """Execute a previously staged mutating MCP call after explicit customer YES."""
        fn_name = str(pending.get("name", ""))
        fn_args = dict(pending.get("args") or {})
        effective_lang = str(pending.get("lang_tag") or lang_tag)
        turn_tools: List[Dict[str, Any]] = []
        turn_guard_blocked = False
        had_error = False

        if fn_name not in ALLOWED_CUSTOMER_TOOLS:
            guards.log_event("slack", user_id, "tool_allowlist", "blocked", fn_name)
            turn_guard_blocked = True
            had_error = True
            raw_reply = f"Tool '{fn_name}' is not allowed."
            turn_tools.append(
                {
                    "name": fn_name,
                    "args": fn_args,
                    "result": {"status": "blocked"},
                    "summary": raw_reply,
                }
            )
        else:
            ok_id, id_reply = guards.check_identity(user_id, fn_name, fn_args)
            if not ok_id:
                guards.log_event("slack", user_id, "identity_check", "blocked", fn_name)
                turn_guard_blocked = True
                had_error = True
                raw_reply = id_reply
                turn_tools.append(
                    {
                        "name": fn_name,
                        "args": fn_args,
                        "result": {"status": "blocked"},
                        "summary": id_reply,
                    }
                )
            else:
                try:
                    tool_result = asyncio.run(
                        _call_mcp_tool_async(
                            self.desk_url,
                            self.desk_token,
                            fn_name,
                            fn_args,
                        )
                    )
                except DeskServerUnavailableError:
                    print(
                        f"[Error] Desk Server unavailable or token refused while calling '{fn_name}'.",
                        file=sys.stderr,
                    )
                    self._record_and_save_slack_chat(
                        conv_key,
                        redacted_text,
                        SERVICE_BUSY_REPLY,
                        user_id=user_id,
                        customer_name=customer_name,
                        tools=turn_tools,
                        had_error=True,
                        guard_blocked=False,
                        opted_out=opted_out,
                    )
                    return SERVICE_BUSY_REPLY

                locked, _ = guards.note_tool_result(
                    user_id,
                    fn_name,
                    tool_result.get("message", "") if isinstance(tool_result, dict) else "",
                )
                if locked:
                    guards.log_event("slack", user_id, "lockout", "blocked", fn_name)
                    turn_guard_blocked = True
                if (
                    fn_name == "desk_book_viewing"
                    and isinstance(tool_result, dict)
                    and tool_result.get("status") == "success"
                ):
                    guards.note_booking(user_id, str(fn_args.get("customer_name", "")))
                customer_memory.update_profile_from_tool(
                    user_id,
                    fn_name,
                    fn_args,
                    tool_result,
                    preferred_language=effective_lang,
                )
                turn_tools.append(
                    {
                        "name": fn_name,
                        "args": fn_args,
                        "result": tool_result if isinstance(tool_result, dict) else {},
                        "summary": str(tool_result.get("message", ""))[:300]
                        if isinstance(tool_result, dict)
                        else str(tool_result)[:300],
                    }
                )
                raw_reply = _format_confirmed_slack_reply(
                    fn_name,
                    tool_result if isinstance(tool_result, dict) else {},
                )

        pre_filter = clean_reply(raw_reply).strip()
        final_reply = guards.filter_output(pre_filter) if pre_filter else "Your request has been processed."
        if final_reply != pre_filter:
            guards.log_event("slack", user_id, "filter_output", "scrubbed", final_reply)

        hist_contents = list(self.histories.get(conv_key, []))
        hist_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=redacted_text)]))
        hist_contents.append(types.Content(role="model", parts=[types.Part.from_text(text=final_reply)]))
        self.histories[conv_key] = _trim_history(hist_contents, MAX_HISTORY_MESSAGES)
        self._persist_conv_state(
            conv_key,
            add_user_text=redacted_text,
            add_model_text=final_reply,
        )
        self._record_and_save_slack_chat(
            conv_key,
            redacted_text,
            final_reply,
            user_id=user_id,
            customer_name=customer_name,
            tools=turn_tools,
            had_error=had_error or turn_guard_blocked,
            guard_blocked=turn_guard_blocked,
            opted_out=opted_out,
        )
        return final_reply

    def handle_user_message(
        self,
        conv_key: str,
        user_text: str,
        user_id: Optional[str] = None,
        customer_name: Optional[str] = None,
    ) -> str:
        """Run the 5-turn Gemini + MCP tool loop for one Slack message."""
        if not user_text.strip():
            return "Assalam-o-Alaikum! How can I help you find or book a property viewing in Karachi today?"

        if customer_memory.is_forget_request(user_text):
            lock = self._get_lock(conv_key)
            with lock:
                if user_id:
                    customer_memory.forget_customer(user_id)
                self.histories.pop(conv_key, None)
                self.persisted_histories.pop(conv_key, None)
                self.chat_sessions.pop(conv_key, None)
                self.chat_messages.pop(conv_key, None)
                self.customer_names.pop(conv_key, None)
                self.pending_actions.pop(conv_key, None)
            return customer_memory.FORGET_REPLY

        opted_out = followups.is_opt_out_text(user_text)

        ok_input, blocked_reply, guard_name = guards.check_input(user_id, user_text)
        if not ok_input:
            guards.log_event("slack", user_id, guard_name, "blocked", user_text)
            lock = self._get_lock(conv_key)
            with lock:
                self._record_and_save_slack_chat(
                    conv_key,
                    user_text,
                    blocked_reply,
                    user_id=user_id,
                    customer_name=customer_name,
                    tools=[
                        {
                            "name": f"guard_{guard_name}",
                            "args": {},
                            "result": {"status": "blocked"},
                            "summary": blocked_reply,
                        }
                    ],
                    had_error=True,
                    guard_blocked=True,
                    opted_out=opted_out,
                )
            return blocked_reply

        redacted_text = guards.redact(user_text)
        lang_tag = customer_memory.detect_language_tag(user_text)

        lock = self._get_lock(conv_key)
        with lock:
            pending = self.pending_actions.get(conv_key)
            if pending is not None:
                norm_reply = guards.normalize(user_text).strip()
                if _YES_CONFIRM_RE.match(norm_reply):
                    self.pending_actions.pop(conv_key, None)
                    return self._execute_confirmed_pending_action(
                        conv_key,
                        pending,
                        redacted_text,
                        user_id=user_id,
                        customer_name=customer_name,
                        lang_tag=lang_tag,
                        opted_out=opted_out,
                    )
                if _NO_CONFIRM_RE.match(norm_reply):
                    self.pending_actions.pop(conv_key, None)
                    cancel_msg = "Okay, I cancelled that request. No changes were made."
                    hist_contents = list(self.histories.get(conv_key, []))
                    hist_contents.append(
                        types.Content(role="user", parts=[types.Part.from_text(text=redacted_text)])
                    )
                    hist_contents.append(
                        types.Content(role="model", parts=[types.Part.from_text(text=cancel_msg)])
                    )
                    self.histories[conv_key] = _trim_history(hist_contents, MAX_HISTORY_MESSAGES)
                    self._persist_conv_state(
                        conv_key,
                        add_user_text=redacted_text,
                        add_model_text=cancel_msg,
                    )
                    self._record_and_save_slack_chat(
                        conv_key,
                        redacted_text,
                        cancel_msg,
                        user_id=user_id,
                        customer_name=customer_name,
                        tools=[],
                        had_error=False,
                        guard_blocked=False,
                        opted_out=opted_out,
                    )
                    return cancel_msg
                # Customer changed their mind or typed a new request; drop stale confirmation.
                self.pending_actions.pop(conv_key, None)

            prior_history = list(self.histories.get(conv_key, []))
            working_contents = list(prior_history)
            user_msg_idx = len(working_contents)
            working_contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=redacted_text)],
                )
            )

            profile = customer_memory.load_profile(user_id)
            profile_hint = customer_memory.format_profile_hint(profile)

            config = types.GenerateContentConfig(
                system_instruction=build_system_instruction(include_faq=True).replace("search_faq", "desk_search_faq"),
                tools=self.gemini_tools,
                temperature=0.2,
            )

            slack_chat_id, slack_started_at = self.chat_sessions.get(conv_key, ("", ""))
            if not slack_chat_id:
                slack_chat_id = chat_log.new_chat_id()
                slack_started_at = datetime.now().strftime(chat_log.TIME_FORMAT)
                self.chat_sessions[conv_key] = (slack_chat_id, slack_started_at)

            turn_tools: List[Dict[str, Any]] = []
            turn_guard_blocked = False
            final_reply: Optional[str] = None
            _usage_tok = ai_usage.enter_usage_context("slack", slack_chat_id)
            for _turn in range(MAX_TOOL_TURNS):
                if profile_hint:
                    model_contents = list(working_contents)
                    model_contents[user_msg_idx] = types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=f"{profile_hint}\n\n{redacted_text}")],
                    )
                else:
                    model_contents = working_contents

                try:
                    response = call_gemini_with_retry(
                        client=self.gemini_client,
                        model=GEMINI_MODEL,
                        contents=model_contents,
                        config=config,
                        usage_source="slack",
                        usage_chat_id=slack_chat_id,
                    )
                except Exception as exc:
                    ai_usage.exit_usage_context(_usage_tok)
                    print(f"[Error] Gemini API request failed: {type(exc).__name__}", file=sys.stderr)
                    self._record_and_save_slack_chat(
                        conv_key,
                        redacted_text,
                        SERVICE_BUSY_REPLY,
                        user_id=user_id,
                        customer_name=customer_name,
                        tools=turn_tools,
                        had_error=True,
                        guard_blocked=turn_guard_blocked,
                        opted_out=opted_out,
                    )
                    return SERVICE_BUSY_REPLY

                function_calls = getattr(response, "function_calls", None)
                if function_calls:
                    has_mutating = any(
                        str(fc.name) in MUTATING_CUSTOMER_TOOLS for fc in function_calls
                    )
                    if not has_mutating and response.candidates and response.candidates[0].content:
                        working_contents.append(response.candidates[0].content)

                    tool_parts: List[types.Part] = []
                    staged_mutating: Optional[Dict[str, Any]] = None
                    for fc in function_calls:
                        fn_name = str(fc.name)
                        fn_args = dict(fc.args or {})
                        if fn_name in MUTATING_CUSTOMER_TOOLS:
                            ok_id, id_reply = guards.check_identity(user_id, fn_name, fn_args)
                            if not ok_id:
                                guards.log_event("slack", user_id, "identity_check", "blocked", fn_name)
                                turn_guard_blocked = True
                                tool_result = {"status": "error", "message": id_reply}
                                turn_tools.append(
                                    {
                                        "name": fn_name,
                                        "args": fn_args,
                                        "result": {"status": "blocked"},
                                        "summary": id_reply,
                                    }
                                )
                            else:
                                try:
                                    tool_result = asyncio.run(
                                        _call_mcp_tool_async(
                                            self.desk_url,
                                            self.desk_token,
                                            fn_name,
                                            {**fn_args, "dry_run": True},
                                        )
                                    )
                                except DeskServerUnavailableError:
                                    ai_usage.exit_usage_context(_usage_tok)
                                    print(
                                        f"[Error] Desk Server unavailable or token refused while calling '{fn_name}'.",
                                        file=sys.stderr,
                                    )
                                    self._record_and_save_slack_chat(
                                        conv_key,
                                        redacted_text,
                                        SERVICE_BUSY_REPLY,
                                        user_id=user_id,
                                        customer_name=customer_name,
                                        tools=turn_tools,
                                        had_error=True,
                                        guard_blocked=turn_guard_blocked,
                                        opted_out=opted_out,
                                    )
                                    return SERVICE_BUSY_REPLY

                                if isinstance(tool_result, dict) and tool_result.get("status") == "needs_confirmation":
                                    staged_mutating = {
                                        "name": fn_name,
                                        "args": fn_args,
                                        "lang_tag": lang_tag,
                                    }
                                    break

                                locked, _ = guards.note_tool_result(
                                    user_id,
                                    fn_name,
                                    tool_result.get("message", "") if isinstance(tool_result, dict) else "",
                                )
                                if locked:
                                    guards.log_event("slack", user_id, "lockout", "blocked", fn_name)
                                    turn_guard_blocked = True
                                turn_tools.append(
                                    {
                                        "name": fn_name,
                                        "args": fn_args,
                                        "result": tool_result if isinstance(tool_result, dict) else {},
                                        "summary": str(tool_result.get("message", ""))[:300]
                                        if isinstance(tool_result, dict)
                                        else str(tool_result)[:300],
                                    }
                                )
                            tool_parts.append(
                                types.Part.from_function_response(
                                    name=fn_name,
                                    response={"result": tool_result},
                                )
                            )
                            continue
                        if fn_name not in ALLOWED_CUSTOMER_TOOLS:
                            guards.log_event("slack", user_id, "tool_allowlist", "blocked", fn_name)
                            turn_guard_blocked = True
                            tool_result = {
                                "status": "error",
                                "message": f"Tool '{fn_name}' is not allowed.",
                            }
                            turn_tools.append(
                                {
                                    "name": fn_name,
                                    "args": fn_args,
                                    "result": {"status": "blocked"},
                                    "summary": tool_result["message"],
                                }
                            )
                        else:
                            ok_id, id_reply = guards.check_identity(user_id, fn_name, fn_args)
                            if not ok_id:
                                guards.log_event("slack", user_id, "identity_check", "blocked", fn_name)
                                turn_guard_blocked = True
                                tool_result = {"status": "error", "message": id_reply}
                                turn_tools.append(
                                    {
                                        "name": fn_name,
                                        "args": fn_args,
                                        "result": {"status": "blocked"},
                                        "summary": id_reply,
                                    }
                                )
                            else:
                                try:
                                    tool_result = asyncio.run(
                                        _call_mcp_tool_async(
                                            self.desk_url,
                                            self.desk_token,
                                            fn_name,
                                            fn_args,
                                        )
                                    )
                                except DeskServerUnavailableError:
                                    ai_usage.exit_usage_context(_usage_tok)
                                    print(
                                        f"[Error] Desk Server unavailable or token refused while calling '{fn_name}'.",
                                        file=sys.stderr,
                                    )
                                    self._record_and_save_slack_chat(
                                        conv_key,
                                        redacted_text,
                                        SERVICE_BUSY_REPLY,
                                        user_id=user_id,
                                        customer_name=customer_name,
                                        tools=turn_tools,
                                        had_error=True,
                                        guard_blocked=turn_guard_blocked,
                                        opted_out=opted_out,
                                    )
                                    return SERVICE_BUSY_REPLY

                                locked, _ = guards.note_tool_result(
                                    user_id,
                                    fn_name,
                                    tool_result.get("message", "") if isinstance(tool_result, dict) else "",
                                )
                                if locked:
                                    guards.log_event("slack", user_id, "lockout", "blocked", fn_name)
                                    turn_guard_blocked = True
                                if (
                                    fn_name == "desk_book_viewing"
                                    and isinstance(tool_result, dict)
                                    and tool_result.get("status") == "success"
                                ):
                                    guards.note_booking(user_id, str(fn_args.get("customer_name", "")))
                                customer_memory.update_profile_from_tool(
                                    user_id,
                                    fn_name,
                                    fn_args,
                                    tool_result,
                                    preferred_language=lang_tag,
                                )
                                turn_tools.append(
                                    {
                                        "name": fn_name,
                                        "args": fn_args,
                                        "result": tool_result if isinstance(tool_result, dict) else {},
                                        "summary": str(tool_result.get("message", ""))[:300]
                                        if isinstance(tool_result, dict)
                                        else str(tool_result)[:300],
                                    }
                                )

                        tool_parts.append(
                            types.Part.from_function_response(
                                name=fn_name,
                                response={"result": tool_result},
                            )
                        )

                    if staged_mutating is not None:
                        self.pending_actions[conv_key] = staged_mutating
                        confirm_raw = _describe_pending_slack_action(
                            staged_mutating["name"],
                            staged_mutating["args"],
                        )
                        confirm_reply = guards.filter_output(clean_reply(confirm_raw))
                        if not confirm_reply:
                            confirm_reply = "Please reply YES to confirm or NO to cancel."
                        hist_contents = list(prior_history)
                        hist_contents.append(
                            types.Content(role="user", parts=[types.Part.from_text(text=redacted_text)])
                        )
                        hist_contents.append(
                            types.Content(role="model", parts=[types.Part.from_text(text=confirm_reply)])
                        )
                        self.histories[conv_key] = _trim_history(hist_contents, MAX_HISTORY_MESSAGES)
                        self._persist_conv_state(
                            conv_key,
                            add_user_text=redacted_text,
                            add_model_text=confirm_reply,
                        )
                        self._record_and_save_slack_chat(
                            conv_key,
                            redacted_text,
                            confirm_reply,
                            user_id=user_id,
                            customer_name=customer_name,
                            tools=turn_tools,
                            had_error=turn_guard_blocked,
                            guard_blocked=turn_guard_blocked,
                            opted_out=opted_out,
                        )
                        ai_usage.exit_usage_context(_usage_tok)
                        return confirm_reply

                    if has_mutating and response.candidates and response.candidates[0].content:
                        working_contents.append(response.candidates[0].content)
                    working_contents.append(
                        types.Content(
                            role="tool",
                            parts=tool_parts,
                        )
                    )
                    continue

                if response.candidates and response.candidates[0].content:
                    working_contents.append(response.candidates[0].content)

                pre_filter = clean_reply(_extract_gemini_text(response)).strip()
                if not pre_filter:
                    cleaned = "I could not generate a response right now. Please try asking again."
                else:
                    cleaned = guards.filter_output(pre_filter)
                    if cleaned != pre_filter:
                        guards.log_event("slack", user_id, "filter_output", "scrubbed", cleaned)
                final_reply = cleaned
                break

            ai_usage.exit_usage_context(_usage_tok)

            if final_reply is None:
                final_reply = (
                    "I needed too many steps to complete that request. "
                    "Please send your request again with the exact property ID, date, or time."
                )
                working_contents.append(
                    types.Content(
                        role="model",
                        parts=[types.Part.from_text(text=final_reply)],
                    )
                )

            self.histories[conv_key] = _trim_history(working_contents, MAX_HISTORY_MESSAGES)
            self._persist_conv_state(
                conv_key,
                add_user_text=redacted_text,
                add_model_text=final_reply,
            )
            self._record_and_save_slack_chat(
                conv_key,
                redacted_text,
                final_reply,
                user_id=user_id,
                customer_name=customer_name,
                tools=turn_tools,
                had_error=turn_guard_blocked,
                guard_blocked=turn_guard_blocked,
                opted_out=opted_out,
            )
            return final_reply


def _strip_bot_mention(text: str, bot_user_id: Optional[str]) -> str:
    """Remove the bot's @mention tag from Slack message text."""
    cleaned = text or ""
    if bot_user_id:
        cleaned = re.sub(rf"<@{re.escape(bot_user_id)}>", "", cleaned)
    else:
        cleaned = re.sub(r"^<@[A-Z0-9]+>\s*", "", cleaned)
    return cleaned.strip()


def _is_bot_event(event: Dict[str, Any], bot_user_id: Optional[str]) -> bool:
    """Return True if the event was sent by this bot or another bot."""
    if event.get("bot_id") or event.get("bot_profile"):
        return True
    if event.get("subtype") in ("bot_message", "message_changed", "message_deleted"):
        return True
    if bot_user_id and event.get("user") == bot_user_id:
        return True
    return False


def _build_slack_app(bot_token: str, desk_bot: SlackDeskBot) -> App:
    """Create the Slack Bolt App and register @mention and DM handlers."""
    app = App(token=bot_token)

    bot_user_id: Optional[str] = None
    try:
        auth_info = app.client.auth_test()
        bot_user_id = auth_info.get("user_id")
    except Exception as exc:
        print(f"[Warning] Could not resolve bot user ID via auth_test: {type(exc).__name__}", file=sys.stderr)

    def _resolve_user_name(slack_user_id: Optional[str]) -> Optional[str]:
        if not slack_user_id:
            return None
        cached = desk_bot.user_name_cache.get(slack_user_id)
        if cached is not None:
            return cached or None
        try:
            info = app.client.users_info(user=slack_user_id)
            user_obj = info.get("user") or {}
            profile = user_obj.get("profile") or {}
            resolved = str(
                profile.get("real_name") or profile.get("display_name") or user_obj.get("real_name") or ""
            ).strip()
            desk_bot.user_name_cache[slack_user_id] = resolved
            return resolved or None
        except Exception:
            desk_bot.user_name_cache[slack_user_id] = ""
            return None

    @app.event("app_mention")
    def handle_mention(event: Dict[str, Any], say: Any, body: Optional[Dict[str, Any]] = None) -> None:
        if _is_bot_event(event, bot_user_id):
            return
        channel = str(event.get("channel", ""))
        ts = str(event.get("ts", ""))
        eid = str((body or {}).get("event_id") or event.get("event_id") or "")
        if not desk_bot.mark_event_seen(channel, ts, event_id=eid or None):
            return

        thread_ts = str(event.get("thread_ts") or ts)
        conv_key = f"thread:{channel}:{thread_ts}"
        slack_user_id = str(event.get("user") or "") or None
        user_text = _strip_bot_mention(str(event.get("text", "")), bot_user_id)

        try:
            reply = desk_bot.handle_user_message(
                conv_key, user_text, user_id=slack_user_id, customer_name=_resolve_user_name(slack_user_id)
            )
        except Exception as exc:
            print(f"[Error] Unexpected failure handling mention: {type(exc).__name__}", file=sys.stderr)
            reply = SERVICE_BUSY_REPLY

        say(text=guards.filter_output(clean_reply(reply)), thread_ts=thread_ts)

    @app.event("message")
    def handle_direct_message(event: Dict[str, Any], say: Any, body: Optional[Dict[str, Any]] = None) -> None:
        if event.get("channel_type") != "im":
            return
        if _is_bot_event(event, bot_user_id):
            return

        channel = str(event.get("channel", ""))
        ts = str(event.get("ts", ""))
        eid = str((body or {}).get("event_id") or event.get("event_id") or "")
        if not desk_bot.mark_event_seen(channel, ts, event_id=eid or None):
            return

        user_id = str(event.get("user") or channel)
        thread_ts = str(event.get("thread_ts") or ts)
        conv_key = f"dm:{user_id}"
        slack_user_id = str(event.get("user") or "") or None
        user_text = _strip_bot_mention(str(event.get("text", "")), bot_user_id)

        try:
            reply = desk_bot.handle_user_message(
                conv_key, user_text, user_id=slack_user_id, customer_name=_resolve_user_name(slack_user_id)
            )
        except Exception as exc:
            print(f"[Error] Unexpected failure handling DM: {type(exc).__name__}", file=sys.stderr)
            reply = SERVICE_BUSY_REPLY

        say(text=guards.filter_output(clean_reply(reply)), thread_ts=thread_ts)

    return app


def main() -> None:
    load_dotenv()

    required_vars = (
        "SLACK_BOT_TOKEN",
        "SLACK_APP_TOKEN",
        "GEMINI_API_KEY",
        "DESK_SERVER_TOKEN",
    )
    missing = [name for name in required_vars if not os.getenv(name)]
    if missing:
        print(
            f"Error: Missing required environment variable(s) in .env: {', '.join(missing)}",
            file=sys.stderr,
        )
        sys.exit(1)

    slack_bot_token = os.getenv("SLACK_BOT_TOKEN") or ""
    slack_app_token = os.getenv("SLACK_APP_TOKEN") or ""
    gemini_api_key = os.getenv("GEMINI_API_KEY") or ""
    desk_token = os.getenv("DESK_SERVER_TOKEN") or ""
    desk_url = os.getenv("DESK_SERVER_URL") or DESK_SERVER_URL

    try:
        declarations = asyncio.run(_fetch_mcp_tools_async(desk_url, desk_token))
    except DeskServerUnavailableError:
        print(
            f"Error: Could not load tools from Desk Server at {desk_url}. "
            "Make sure Desk Server is running ('uv run python desk_server.py --http') "
            "and DESK_SERVER_TOKEN in .env matches.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Loaded {len(declarations)} tools from Desk Server: {[d.name for d in declarations]}")

    gemini_client = genai.Client(api_key=gemini_api_key)
    gemini_tools = [types.Tool(function_declarations=declarations)]
    desk_bot = SlackDeskBot(
        gemini_client=gemini_client,
        gemini_tools=gemini_tools,
        desk_token=desk_token,
        desk_url=desk_url,
    )

    slack_app = _build_slack_app(slack_bot_token, desk_bot)
    print("Prime Time Properties Slack bot is running in Socket Mode...")
    SocketModeHandler(slack_app, slack_app_token).start()


if __name__ == "__main__":
    main()
