"""
test_ux_confirm_resume.py - Offline checks for:
  1. Web session persistence & reload (chat_log.load_chat, durable web_sessions,
     app._rebuild_messages_and_contents, and customer confirmation cards in app.py).
  2. Slack YES/NO pending confirmation for desk_book_viewing, desk_cancel_viewing,
     and desk_reschedule_viewing (zero writes until YES, NO cancels cleanly,
     restarted bot resumes pending confirmation, identity guard enforced on YES).
No Gemini, no Slack, no Streamlit runtime, no changes to real data files.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from google.genai import types

import agent
import chat_log
import customer_memory
import durable
import guards
import slack_bot

BASE_DIR = Path(__file__).resolve().parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_real_files() -> Dict[Path, str]:
    files: List[Path] = [
        BASE_DIR / "properties.csv",
        BASE_DIR / "agents.csv",
        BASE_DIR / "agent_slots.csv",
        BASE_DIR / "viewings.csv",
        BASE_DIR / "viewings_log.csv",
        BASE_DIR / "staff_alerts.log",
        BASE_DIR / "guard_log.csv",
        BASE_DIR / "admin_chats_seen.json",
        BASE_DIR / "linked_customers.json",
        BASE_DIR / "followups.csv",
        BASE_DIR / "followup_log.csv",
    ]
    real_chat_dir = BASE_DIR / "chat_logs"
    if real_chat_dir.exists():
        files.extend(sorted(real_chat_dir.glob("*")))
    return {p: _sha256_file(p) for p in files if p.is_file()}


def _load_app_helpers():
    src = (BASE_DIR / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    wanted = {
        "_rebuild_messages_and_contents",
        "_stable_action_key",
        "_serialize_pending_checkpoint",
        "_deserialize_pending_action",
        "_execute_ui_action_once",
    }
    ns: Dict[str, Any] = {
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Any,
        "Tuple": tuple,
        "types": types,
        "guards": guards,
        "durable": durable,
        "hashlib": hashlib,
        "json": json,
        "time": __import__("time"),
    }
    exec("from typing import Any, Dict, List, Optional, Tuple\n", ns)
    found = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            seg = ast.get_source_segment(src, node)
            assert seg
            exec(seg, ns)
            found.add(node.name)
    assert found == wanted, f"Missing helpers in app.py: {wanted - found}"
    return (
        ns["_rebuild_messages_and_contents"],
        ns["_stable_action_key"],
        ns["_serialize_pending_checkpoint"],
        ns["_deserialize_pending_action"],
        ns["_execute_ui_action_once"],
        src,
    )


def main() -> int:
    before_hashes = _snapshot_real_files()
    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" ({detail})" if detail else ""))

    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_ux_test_"))
    orig_props = agent.PROPERTIES_CSV
    orig_chat_dir = chat_log.CHAT_DIR
    orig_guard_log = guards.GUARD_LOG_FILE
    orig_linked = guards.LINKED_CUSTOMERS_FILE
    orig_env_state = os.environ.get("DURABLE_STATE_DIR")
    orig_mcp_call = slack_bot._call_mcp_tool_async

    try:
        temp_state = tmp_dir / "state"
        temp_chats = tmp_dir / "chat_logs"
        temp_props = tmp_dir / "properties.csv"
        temp_props.write_text(
            "property_id,area,listing,type,bedrooms,price,status\n"
            "109,Clifton,rent,flat,3,220000,available\n",
            encoding="utf-8",
        )
        os.environ["DURABLE_STATE_DIR"] = str(temp_state)
        agent.PROPERTIES_CSV = temp_props
        chat_log.CHAT_DIR = temp_chats
        guards.GUARD_LOG_FILE = tmp_dir / "guard_log.csv"
        guards.LINKED_CUSTOMERS_FILE = tmp_dir / "linked_customers.json"
        guards.reset_state()

        # 1. Web session reload, app.py UI checks, and durable waiting_confirm / tool_done checkpoints
        rebuild_fn, _stable_fn, ser_cp_fn, deser_cp_fn, exec_once_fn, app_src = _load_app_helpers()
        sample_msgs = [
            {"role": "user", "content": "Clifton mein flat dikhao"},
            {
                "role": "assistant",
                "content": "Property 109 Clifton mein available hai.",
                "tools": [{"name": "search_properties", "args": {"area": "Clifton"}, "result": {"status": "success"}, "summary": "1 match"}],
            },
            {"role": "user", "content": "0300-1234567 par call karo"},
        ]
        chat_log.save_chat("CH-WEBRES1", "2026-12-23 12:00:00", sample_msgs)
        durable.save_web_session("CH-WEBRES1", "web-uid-999", "2026-12-23 12:00:00")
        loaded_chat = chat_log.load_chat("CH-WEBRES1")
        loaded_meta = durable.load_web_session("CH-WEBRES1")
        assert loaded_chat is not None and loaded_meta is not None
        rebuilt_msgs, rebuilt_contents = rebuild_fn(loaded_chat)

        check(
            "Web session chat + guard_user_id reload cleanly after restart",
            len(rebuilt_msgs) == 3
            and len(rebuilt_contents) == 3
            and loaded_meta.get("guard_user_id") == "web-uid-999"
            and "[phone hidden]" in rebuilt_contents[-1].parts[0].text,
            f"msgs={len(rebuilt_msgs)}, contents={len(rebuilt_contents)}",
        )

        # (a) Restart while waiting_confirm (PENDING card visible before user clicks Confirm/Cancel)
        fake_signed_mc = types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(name="search_properties", args={"property_id": "109"}),
                    thought_signature=b"sig-search",
                ),
                types.Part(
                    function_call=types.FunctionCall(
                        name="book_viewing",
                        args={"customer_name": "Zainab", "property_id": "109", "viewing_time": "2026-12-25 15:00"},
                    ),
                    thought_signature=b"sig-book",
                ),
            ],
        )
        fake_fc_list = [p.function_call for p in fake_signed_mc.parts]
        paused_act = {
            "action_key": "act-test001122",
            "name": "book_viewing",
            "args": {"customer_name": "Zainab", "property_id": "109", "viewing_time": "2026-12-25 15:00"},
            "summary": "Book viewing for Zainab on Property 109",
            "other_parts": [
                types.Part.from_function_response(
                    name="search_properties",
                    response={"result": {"status": "success", "count": 1}},
                )
            ],
            "prior_recorded": [{"name": "search_properties", "args": {"property_id": "109"}, "summary": "1 avail", "result": {"status": "success"}}],
        }
        cp_wait = ser_cp_fn("waiting_confirm", paused_act, function_calls=fake_fc_list, model_content=fake_signed_mc)
        durable.save_web_session("CH-WEBRES1", "web-uid-999", "2026-12-23 12:00:00", pending_checkpoint=cp_wait)
        reloaded_cp_wait = durable.load_web_checkpoint("CH-WEBRES1")
        assert reloaded_cp_wait is not None and reloaded_cp_wait.get("status") == "waiting_confirm"
        res_act, res_fc_content, res_tool_result = deser_cp_fn(reloaded_cp_wait, chat_id="CH-WEBRES1")
        assert res_act is not None and res_fc_content is not None
        post_restart_contents = list(rebuilt_contents) + [res_fc_content]
        check(
            "Restart during waiting_confirm restores action_key, pending_action, other_parts, and thought_signature",
            res_act["action_key"] == "act-test001122"
            and res_act["name"] == "book_viewing"
            and res_act["args"]["customer_name"] == "Zainab"
            and len(res_act["other_parts"]) == 1
            and res_act["other_parts"][0].function_response.name == "search_properties"
            and res_tool_result is None
            and post_restart_contents[-1].role == "model"
            and len(post_restart_contents[-1].parts) == 2
            and post_restart_contents[-1].parts[1].function_call.name == "book_viewing"
            and post_restart_contents[-1].parts[0].thought_signature == b"sig-search"
            and post_restart_contents[-1].parts[1].thought_signature == b"sig-book",
        )

        # (b) Idempotency via durable.run_once on Confirm & Cancel + Restart during tool_done
        tool_exec_count = 0

        def _fake_mutating_tool(**kwargs: Any) -> Dict[str, Any]:
            nonlocal tool_exec_count
            tool_exec_count += 1
            return {"status": "success", "booking_id": "PT-CHK123", "message": "Viewing booked!", "args": kwargs}

        first_res = exec_once_fn(
            res_act,
            "confirm",
            "web-uid-999",
            lambda *_a: (True, ""),
            lambda *_a: None,
            lambda _n: _fake_mutating_tool,
            chat_id="CH-WEBRES1",
        )
        second_res = exec_once_fn(
            res_act,
            "confirm",
            "web-uid-999",
            lambda *_a: (True, ""),
            lambda *_a: None,
            lambda _n: _fake_mutating_tool,
            chat_id="CH-WEBRES1",
        )
        check(
            "Repeating Confirm with same action_key calls tool once and returns cached result",
            tool_exec_count == 1
            and first_res.get("booking_id") == "PT-CHK123"
            and second_res == first_res,
            f"tool_exec_count={tool_exec_count}",
        )

        cancel_act = {
            "action_key": "act-cancel9988",
            "name": "cancel_viewing",
            "args": {"customer_name": "Zainab", "booking_id": "PT-CHK123"},
        }
        cancel_calls = 0

        def _unused_tool(**_kw: Any) -> Dict[str, Any]:
            nonlocal cancel_calls
            cancel_calls += 1
            return {"status": "error"}

        c1 = exec_once_fn(
            cancel_act,
            "cancel",
            "web-uid-999",
            lambda *_a: (True, ""),
            lambda *_a: None,
            lambda _n: _unused_tool,
            chat_id="CH-WEBRES1",
        )
        c2 = exec_once_fn(
            cancel_act,
            "cancel",
            "web-uid-999",
            lambda *_a: (True, ""),
            lambda *_a: None,
            lambda _n: _unused_tool,
            chat_id="CH-WEBRES1",
        )
        cached_cancel_entry = durable.load_state("run_once", "ui:act-cancel9988")
        check(
            "Repeating Cancel with same action_key returns cached cancelled result cleanly",
            cancel_calls == 0
            and c1.get("status") == "cancelled"
            and c2 == c1
            and isinstance(cached_cancel_entry, dict)
            and cached_cancel_entry.get("status") == "done",
        )

        cp_done = ser_cp_fn("tool_done", res_act, tool_result=first_res)
        durable.save_web_checkpoint("CH-WEBRES1", cp_done)
        # Simulate Ctrl+C + restart: load checkpoint and resume with saved tool_result without calling tool again
        reloaded_cp_done = durable.load_web_checkpoint("CH-WEBRES1")
        assert reloaded_cp_done is not None and reloaded_cp_done.get("status") == "tool_done"
        done_act, done_fc_content, done_res = deser_cp_fn(reloaded_cp_done, chat_id="CH-WEBRES1")
        assert done_act is not None and done_fc_content is not None and done_res is not None
        assert done_act["action_key"] == "act-test001122"
        assert done_fc_content.parts[1].thought_signature == b"sig-book"
        # Legacy checkpoint without model_content never emits an unsigned function_call and keeps deterministic action_key
        legacy_act = {k: v for k, v in paused_act.items() if k != "action_key"}
        legacy_cp = ser_cp_fn("tool_done", legacy_act, function_calls=fake_fc_list, tool_result=first_res)
        leg_restored_1, legacy_fc, _ = deser_cp_fn(legacy_cp, chat_id="CH-WEBRES1")
        leg_restored_2, _, _ = deser_cp_fn(legacy_cp, chat_id="CH-WEBRES1")
        assert legacy_fc is None
        assert leg_restored_1 is not None and leg_restored_2 is not None
        assert leg_restored_1["action_key"] == leg_restored_2["action_key"] and leg_restored_1["action_key"].startswith("act-")
        # Verify clearing checkpoint after completion leaves None while preserving guard_user_id
        durable.save_web_checkpoint("CH-WEBRES1", None)
        after_clear_meta = durable.load_web_session("CH-WEBRES1")
        check(
            "Restart during tool_done resumes from saved tool_result without re-running tool",
            tool_exec_count == 1
            and done_res.get("booking_id") == "PT-CHK123"
            and done_fc_content.parts[1].function_call.name == "book_viewing"
            and after_clear_meta is not None
            and after_clear_meta.get("guard_user_id") == "web-uid-999"
            and after_clear_meta.get("pending_checkpoint") is None,
            f"tool_exec_count={tool_exec_count}",
        )
        check(
            "Streamlit Rule 4 enabled + customer cards + double-click lock & in-card wait messages present",
            "st.session_state.rule4_enabled = True" in app_src
            and "Confirm your booking" in app_src
            and "Confirm your reschedule" in app_src
            and "Confirm your cancellation" in app_src
            and "Viewing Rescheduled" in app_src
            and "Viewing Cancelled" in app_src
            and "disabled=is_submitting" in app_src
            and "PROCESSING" in app_src
            and "Please wait, booking your viewing..." in app_src
            and "Please wait, cancelling your booking..." in app_src
            and "Please wait, rescheduling your viewing..." in app_src
            and "Please wait, cancelling your request..." in app_src,
        )

        # 2. Slack YES/NO pending confirmation across Book, Cancel, Reschedule + Restart
        class _FakeFC:
            def __init__(self, name: str, args: Dict[str, Any]) -> None:
                self.name = name
                self.args = args

        class _FakeResp:
            def __init__(self, text: str = "", function_calls: List[Any] | None = None) -> None:
                self.text = text
                self.function_calls = function_calls or []
                self.candidates = []

        class _FakeModels:
            def __init__(self, queue: List[_FakeResp]) -> None:
                self.queue = list(queue)
                self.calls = 0

            def generate_content(self, **_kwargs: Any) -> Any:
                self.calls += 1
                if self.queue:
                    return self.queue.pop(0)
                return _FakeResp(text="Fallback reply")

        mcp_calls: List[tuple[str, Dict[str, Any]]] = []

        async def _fake_mcp(_url: str, _token: str, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            mcp_calls.append((tool_name, dict(args)))
            if tool_name == "desk_search_properties":
                return {
                    "status": "success",
                    "properties": [{"property_id": "109", "area": "Clifton", "listing": "rent", "bedrooms": 3}],
                }
            if tool_name in slack_bot.MUTATING_CUSTOMER_TOOLS and args.get("dry_run"):
                return {
                    "status": "needs_confirmation",
                    "property_id": str(args.get("property_id", "109")),
                    "message": "Ready for customer confirmation.",
                }
            if tool_name == "desk_book_viewing":
                return {
                    "status": "success",
                    "booking_id": "PT-UX9999",
                    "agent_name": "Hamza",
                    "property_details": {"property_id": "109", "area": "Clifton", "listing": "rent", "bedrooms": 3},
                    "message": "Viewing booked for Zainab! Booking ID: PT-UX9999.",
                }
            if tool_name == "desk_reschedule_viewing":
                return {
                    "status": "success",
                    "booking_id": "PT-UX9999",
                    "agent_name": "Hamza",
                    "message": "Viewing rescheduled to 2026-12-26 16:00.",
                }
            if tool_name == "desk_cancel_viewing":
                return {
                    "status": "success",
                    "booking_id": "PT-UX9999",
                    "message": "Viewing PT-UX9999 cancelled.",
                }
            return {"status": "error", "message": "Unknown"}

        slack_bot._call_mcp_tool_async = _fake_mcp

        models1 = _FakeModels(
            [
                # Turn 1: search + book together -> search runs, book pauses for YES/NO
                _FakeResp(
                    function_calls=[
                        _FakeFC("desk_search_properties", {"area": "Clifton", "listing": "rent"}),
                        _FakeFC(
                            "desk_book_viewing",
                            {"customer_name": "Zainab", "property_id": "109", "viewing_time": "2026-12-25 15:00"},
                        ),
                    ]
                ),
                # Turn 3 (after NO): stage book again so we can test restart + YES
                _FakeResp(
                    function_calls=[
                        _FakeFC(
                            "desk_book_viewing",
                            {"customer_name": "Zainab", "property_id": "109", "viewing_time": "2026-12-25 15:00"},
                        ),
                    ]
                ),
            ]
        )
        bot1 = slack_bot.SlackDeskBot(
            gemini_client=type("GC", (), {"models": models1})(),
            gemini_tools=[],
            desk_token="tok",
        )

        # Stage book -> search + dry_run pre-check run via MCP, real book write must NOT run yet
        r_stage = bot1.handle_user_message("dm:U_Z", "109 book kardo Zainab 25 Dec 3 PM", user_id="U_Z")
        mut_before_no = [
            c for c in mcp_calls
            if c[0] in slack_bot.MUTATING_CUSTOMER_TOOLS and not c[1].get("dry_run")
        ]
        check(
            "Book staging runs read-only search/pre-check only and asks YES/NO",
            "Please confirm your booking" in r_stage
            and "Reply YES to confirm or NO to cancel." in r_stage
            and mcp_calls[0][0] == "desk_search_properties"
            and len(mut_before_no) == 0,
            f"mcp_calls={mcp_calls}",
        )

        # NO -> cancels without MCP or Gemini calls
        calls_before_no = models1.calls
        r_no = bot1.handle_user_message("dm:U_Z", "nahi", user_id="U_Z")
        mut_after_no = [
            c for c in mcp_calls
            if c[0] in slack_bot.MUTATING_CUSTOMER_TOOLS and not c[1].get("dry_run")
        ]
        check(
            "NO reply cancels pending booking with zero MCP or Gemini calls",
            "cancelled" in r_no.lower()
            and models1.calls == calls_before_no
            and len(mut_after_no) == 0
            and "dm:U_Z" not in bot1.pending_actions,
        )

        # Re-stage, simulate restart with brand new SlackDeskBot instance, confirm with Roman Urdu "haan ji"
        bot1.handle_user_message("dm:U_Z", "dobara book kardo", user_id="U_Z")
        models2 = _FakeModels(
            [
                _FakeResp(
                    function_calls=[
                        _FakeFC(
                            "desk_reschedule_viewing",
                            {"customer_name": "Zainab", "booking_id": "PT-UX9999", "new_time": "2026-12-26 16:00"},
                        )
                    ]
                ),
                _FakeResp(
                    function_calls=[
                        _FakeFC(
                            "desk_cancel_viewing",
                            {"customer_name": "Zainab", "booking_id": "PT-UX9999"},
                        )
                    ]
                ),
            ]
        )
        bot2 = slack_bot.SlackDeskBot(
            gemini_client=type("GC2", (), {"models": models2})(),
            gemini_tools=[],
            desk_token="tok",
        )
        calls_before_yes = models2.calls
        r_yes = bot2.handle_user_message("dm:U_Z", "haan ji", user_id="U_Z")
        prof = customer_memory.load_profile("U_Z")
        check(
            "Restarted bot preserves pending booking and executes once on YES",
            "PT-UX9999" in r_yes
            and models2.calls == calls_before_yes
            and mcp_calls[-1][0] == "desk_book_viewing"
            and prof is not None
            and prof.get("name") == "Zainab",
            f"reply={r_yes}",
        )

        # Reschedule stage -> YES (fresh user to stay within 5 msgs/60s rate limit)
        guards.note_booking("U_R", "Zainab")
        r_resched_stage = bot2.handle_user_message("dm:U_R", "reschedule PT-UX9999", user_id="U_R")
        r_resched_yes = bot2.handle_user_message("dm:U_R", "confirm", user_id="U_R")
        check(
            "Reschedule asks confirmation then executes once on YES",
            "Please confirm your reschedule" in r_resched_stage
            and "2026-12-26 16:00" in r_resched_yes
            and mcp_calls[-1][0] == "desk_reschedule_viewing",
            f"stage={r_resched_stage!r}, yes={r_resched_yes!r}",
        )

        # Cancel stage -> YES (fresh user to stay within 5 msgs/60s rate limit)
        guards.note_booking("U_C", "Zainab")
        r_cancel_stage = bot2.handle_user_message("dm:U_C", "cancel PT-UX9999", user_id="U_C")
        r_cancel_yes = bot2.handle_user_message("dm:U_C", "yes", user_id="U_C")
        check(
            "Cancel asks confirmation then executes once on YES",
            "Please confirm your cancellation" in r_cancel_stage
            and "PT-UX9999 cancelled" in r_cancel_yes
            and mcp_calls[-1][0] == "desk_cancel_viewing",
            f"stage={r_cancel_stage!r}, yes={r_cancel_yes!r}",
        )

        # Identity guard check blocks unauthorized user before staging YES/NO with 0 MCP calls
        models3 = _FakeModels(
            [
                _FakeResp(
                    function_calls=[
                        _FakeFC(
                            "desk_cancel_viewing",
                            {"customer_name": "Zainab", "booking_id": "PT-UX9999"},
                        )
                    ]
                ),
                _FakeResp(
                    text="Please use the name you previously booked with from this account."
                ),
            ]
        )
        bot3 = slack_bot.SlackDeskBot(
            gemini_client=type("GC3", (), {"models": models3})(),
            gemini_tools=[],
            desk_token="tok",
        )
        count_before_intruder = len(mcp_calls)
        r_intruder = bot3.handle_user_message("dm:U_OTHER", "cancel Zainab booking", user_id="U_OTHER")
        check(
            "Identity guard blocks unauthorized user before YES/NO with 0 MCP calls",
            len(mcp_calls) == count_before_intruder
            and "dm:U_OTHER" not in bot3.pending_actions
            and "previously booked with from this account" in r_intruder.lower(),
            f"reply={r_intruder}",
        )

    finally:
        agent.PROPERTIES_CSV = orig_props
        chat_log.CHAT_DIR = orig_chat_dir
        guards.GUARD_LOG_FILE = orig_guard_log
        guards.LINKED_CUSTOMERS_FILE = orig_linked
        guards.reset_state()
        slack_bot._call_mcp_tool_async = orig_mcp_call
        if orig_env_state is None:
            os.environ.pop("DURABLE_STATE_DIR", None)
        else:
            os.environ["DURABLE_STATE_DIR"] = orig_env_state
        shutil.rmtree(tmp_dir, ignore_errors=True)

    after_hashes = _snapshot_real_files()
    check(
        "Real CSVs, logs, linked_customers, and chat_logs unchanged by SHA-256",
        before_hashes == after_hashes,
        f"verified {len(before_hashes)} files",
    )

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"Summary: {passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
