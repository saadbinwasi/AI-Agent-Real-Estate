"""
chat_log.py - Saves every customer chat so the admin console can show it.

One chat = one file: chat_logs/CH-XXXXXX.json
So one person's conversation never gets mixed with another person's.

app.py WRITES these files (save_chat). admin.py only READS them (load_chats).
This file does not import streamlit, so both apps can use it.
"""

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from agent import PLACEHOLDER_NAMES

BASE_DIR = Path(__file__).resolve().parent
CHAT_DIR = BASE_DIR / "chat_logs"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

# Tools whose outcome we show as a chip in the admin console
ACTION_TOOLS = {"book_viewing": "booked", "cancel_viewing": "cancelled", "reschedule_viewing": "rescheduled"}


def new_chat_id() -> str:
    """CH-A696F3 style id, one per chat."""
    return "CH-" + uuid.uuid4().hex[:6].upper()


def _clean_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep only small, safe parts of each tool call (no giant result dicts)."""
    out = []
    for t in tools or []:
        result = t.get("result") or {}
        out.append({
            "name": str(t.get("name", "")),
            "args": {str(k): str(v) for k, v in (t.get("args") or {}).items()},
            "status": str(result.get("status", "")) if isinstance(result, dict) else "",
            "summary": str(t.get("summary", ""))[:300],
        })
    return out


def save_chat(chat_id: str, started_at: str, messages: List[Dict[str, Any]]) -> None:
    """Write the current state of one chat. Never raises, so the customer app can't break because of it."""
    try:
        if not chat_id or not messages:
            return
        CHAT_DIR.mkdir(exist_ok=True)
        path = CHAT_DIR / f"{chat_id}.json"
        now = datetime.now().strftime(TIME_FORMAT)

        # Keep the time of messages that were already saved, give new ones "now"
        old_times: List[str] = []
        try:
            old_times = [m.get("time", "") for m in json.loads(path.read_text(encoding="utf-8")).get("messages", [])]
        except Exception:
            pass

        saved_msgs: List[Dict[str, Any]] = []
        customer_name = ""
        properties: List[str] = []
        actions: List[Dict[str, str]] = []
        had_error = False

        for i, m in enumerate(messages):
            tools = _clean_tools(m.get("tools", []))
            saved_msgs.append({
                "role": m.get("role", "assistant"),
                "content": str(m.get("content", "")),
                "time": old_times[i] if i < len(old_times) and old_times[i] else now,
                "error": bool(m.get("error")),
                "tools": tools,
            })
            had_error = had_error or bool(m.get("error"))
            for t in tools:
                args = t["args"]
                name = args.get("customer_name", "").strip()
                if name and name.lower() not in PLACEHOLDER_NAMES:
                    customer_name = name
                pid = args.get("property_id", "").strip()
                if pid and pid not in properties:
                    properties.append(pid)
                if t["name"] in ACTION_TOOLS:
                    actions.append({
                        "kind": ACTION_TOOLS[t["name"]],
                        "property_id": pid,
                        "ok": "yes" if t["status"] == "success" else "no",
                    })

        data = {
            "chat_id": chat_id,
            "customer_name": customer_name,
            "started_at": started_at,
            "last_activity": saved_msgs[-1]["time"],
            "message_count": len(saved_msgs),
            "properties": properties,
            "actions": actions,
            "had_error": had_error,
            "messages": saved_msgs,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)  # atomic: admin never reads a half-written file
    except Exception:
        pass


def load_chats() -> List[Dict[str, Any]]:
    """All saved chats, newest activity first."""
    chats: List[Dict[str, Any]] = []
    try:
        if not CHAT_DIR.exists():
            return []
        for p in CHAT_DIR.glob("CH-*.json"):
            try:
                chats.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
    except Exception:
        return []
    chats.sort(key=lambda c: c.get("last_activity", ""), reverse=True)
    return chats
