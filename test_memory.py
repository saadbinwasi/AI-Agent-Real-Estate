"""Offline tests for customer_memory.py, privacy validation, profile hints, and Forget-Me.

Runs exclusively against temporary DURABLE_STATE_DIR, temp CSVs, temp chat_logs,
temp followups, and temp linked_customers.json. Never calls Gemini or Slack, and
verifies via SHA-256 that all real project data files remain untouched.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from google.genai import types

import agent
import chat_log
import customer_memory
import durable
import followups
import followup_worker
import guards
import slack_bot

BASE_DIR = Path(__file__).resolve().parent
TZ = ZoneInfo("Asia/Karachi")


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


def _write_csv(path: Path, header: List[str], rows: List[List[Any]]) -> None:
    with open(path, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def main() -> int:
    before_hashes = _snapshot_real_files()
    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_memory_"))

    orig_base = agent.BASE_DIR
    orig_props = agent.PROPERTIES_CSV
    orig_agents = agent.AGENTS_CSV
    orig_slots = agent.AGENT_SLOTS_CSV
    orig_viewings = agent.VIEWINGS_CSV
    orig_viewings_old = agent.VIEWINGS_OLD_CSV
    orig_alerts = agent.STAFF_ALERTS_LOG
    orig_chat_dir = chat_log.CHAT_DIR
    orig_fu_csv = followups.FOLLOWUPS_CSV
    orig_fu_log = followups.FOLLOWUP_LOG_CSV
    orig_guard_log = guards.GUARD_LOG_FILE
    orig_linked = guards.LINKED_CUSTOMERS_FILE
    orig_mcp_call = slack_bot._call_mcp_tool_async

    orig_env_state = os.environ.get("DURABLE_STATE_DIR")
    orig_env_quiet = os.environ.get("FOLLOWUP_QUIET")

    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        tag = "PASS" if ok else "FAIL"
        suffix = f" ({detail})" if detail else ""
        print(f"[{tag}] {name}{suffix}")

    try:
        os.environ["DURABLE_STATE_DIR"] = str(tmp_dir / "state")
        os.environ.pop("FOLLOWUP_QUIET", None)

        temp_props = tmp_dir / "properties.csv"
        temp_agents = tmp_dir / "agents.csv"
        temp_slots = tmp_dir / "agent_slots.csv"
        temp_viewings = tmp_dir / "viewings.csv"
        temp_viewings_old = tmp_dir / "viewings_old.csv"
        temp_alerts = tmp_dir / "staff_alerts.log"
        temp_chats = tmp_dir / "chat_logs"
        temp_chats.mkdir(parents=True, exist_ok=True)

        _write_csv(
            temp_props,
            ["property_id", "area", "type", "listing", "bedrooms", "price_pkr", "status", "listing_url"],
            [
                ["109", "Clifton", "flat", "rent", "3", "220000", "available", ""],
                ["101", "Gulshan-e-Iqbal", "flat", "rent", "2", "55000", "available", ""],
            ],
        )
        _write_csv(
            temp_agents,
            ["agent_name", "areas", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            [
                ["Hamza", "Clifton;DHA Phase 6", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "off"],
                ["Saad", "Gulshan-e-Iqbal", "14:00-19:00", "14:00-19:00", "14:00-19:00", "14:00-19:00", "14:00-19:00", "11:00-15:00", "off"],
            ],
        )
        _write_csv(temp_slots, ["agent_name", "date", "time", "status", "customer_name", "property_id", "listing"], [])
        _write_csv(
            temp_viewings,
            ["customer_name", "property_id", "property_name", "viewing_time", "booked_at", "agent_name", "status", "booking_id"],
            [
                ["Bilal Khan", "109", "Clifton - 3 Bed Flat (Rent)", "Fri 25 Dec 2026 - 3:00 PM", "2026-12-22 10:00:00", "Hamza", "booked", "PT-MEM111"],
            ],
        )
        temp_alerts.write_text("", encoding="utf-8")

        agent.BASE_DIR = tmp_dir
        agent.PROPERTIES_CSV = temp_props
        agent.AGENTS_CSV = temp_agents
        agent.AGENT_SLOTS_CSV = temp_slots
        agent.VIEWINGS_CSV = temp_viewings
        agent.VIEWINGS_OLD_CSV = temp_viewings_old
        agent.STAFF_ALERTS_LOG = temp_alerts
        chat_log.CHAT_DIR = temp_chats
        followups.FOLLOWUPS_CSV = tmp_dir / "followups.csv"
        followups.FOLLOWUP_LOG_CSV = tmp_dir / "followup_log.csv"
        guards.GUARD_LOG_FILE = tmp_dir / "guard_log.csv"
        guards.LINKED_CUSTOMERS_FILE = tmp_dir / "linked_customers.json"
        guards.reset_state()

        # 1. Profile built from search + booking (structured tool args/results only)
        class _FakeFC:
            def __init__(self, name: str, args: Dict[str, Any]) -> None:
                self.name = name
                self.args = args

        class _FakeCand:
            def __init__(self, content: Any) -> None:
                self.content = content

        class _FakeResp:
            def __init__(self, text: str = "", function_calls: Any = None) -> None:
                self.text = text
                self.function_calls = function_calls or []
                self.candidates = (
                    [_FakeCand(types.Content(role="model", parts=[types.Part.from_text(text=text)]))]
                    if text
                    else []
                )

        class _RecordingModels:
            def __init__(self) -> None:
                self.calls = 0
                self.seen_inputs: List[str] = []

            def generate_content(self, **kwargs: Any) -> Any:
                self.calls += 1
                contents = kwargs.get("contents") or []
                snapshot = " | ".join(
                    p.text
                    for c in contents
                    for p in (getattr(c, "parts", None) or [])
                    if getattr(p, "text", None)
                )
                self.seen_inputs.append(snapshot)
                if self.calls == 1:
                    return _FakeResp(
                        function_calls=[
                            _FakeFC(
                                "desk_search_properties",
                                {"area": "Clifton", "listing": "rent", "bedrooms": 3, "max_budget": 250000},
                            )
                        ]
                    )
                if self.calls == 2:
                    return _FakeResp(text="Property 109 Clifton mein available hai.")
                if self.calls == 3:
                    return _FakeResp(
                        function_calls=[
                            _FakeFC(
                                "desk_book_viewing",
                                {"customer_name": "Bilal Khan", "property_id": "109", "viewing_time": "2026-12-25 15:00"},
                            )
                        ]
                    )
                return _FakeResp(text="Aapki viewing Property 109 ke liye book ho gayi hai.")

        async def _fake_mcp(_url: str, _token: str, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            if tool_name == "desk_search_properties":
                return {
                    "status": "success",
                    "properties": [{"property_id": "109", "area": "Clifton", "listing": "rent", "bedrooms": 3, "status": "available"}],
                }
            if tool_name == "desk_book_viewing" and args.get("dry_run"):
                return {
                    "status": "needs_confirmation",
                    "property_id": str(args.get("property_id", "109")),
                    "message": "Ready for customer confirmation.",
                }
            if tool_name == "desk_book_viewing":
                return {
                    "status": "success",
                    "booking_id": "PT-MEM111",
                    "agent_name": "Hamza",
                    "property_details": {"property_id": "109", "area": "Clifton", "listing": "rent", "bedrooms": 3},
                    "message": "Booking confirmed",
                }
            return {"status": "error"}

        slack_bot._call_mcp_tool_async = _fake_mcp
        rec_models = _RecordingModels()
        bot1 = slack_bot.SlackDeskBot(
            gemini_client=type("GC", (), {"models": rec_models})(),
            gemini_tools=[],
            desk_token="tok",
        )

        # First turn: user U_MEM has NO profile yet -> hint must NOT appear
        bot1.handle_user_message(
            "dm:U_MEM",
            "Clifton mein 3 bed flat rent par dikhao",
            user_id="U_MEM",
        )
        no_hint_before = "Known from earlier" not in rec_models.seen_inputs[0]

        # Second turn triggers booking -> stages YES/NO confirmation; "yes" executes booking
        bot1.handle_user_message(
            "dm:U_MEM",
            "109 book kardo Bilal Khan 25 Dec 3 PM",
            user_id="U_MEM",
        )
        bot1.handle_user_message("dm:U_MEM", "yes", user_id="U_MEM")
        prof = customer_memory.load_profile("U_MEM")
        check(
            "Profile built from search + booking with structured fields only",
            prof is not None
            and prof.get("name") == "Bilal Khan"
            and prof.get("preferred_language") == "roman_urdu"
            and prof.get("listing") == "rent"
            and prof.get("areas") == ["Clifton"]
            and prof.get("bedrooms") == 3
            and prof.get("budget_pkr") == 250000
            and prof.get("past_viewings") == [{"property_id": "109", "date": "2026-12-25"}]
            and set(prof.keys()).issubset(customer_memory.ALLOWED_FIELDS),
            f"prof={prof}",
        )

        # 2. Phone number, CNIC, and long free text rejected; extra keys dropped
        bad_san = customer_memory.sanitize_profile_fields(
            {
                "name": "0300-1234567",
                "areas": ["42101-1234567-1", "a" * 80, "Gulshan-e-Iqbal"],
                "secret_note": "free text should be dropped",
                "listing": "rent",
            }
        )
        check(
            "Phone number, CNIC, long free text, and non-allowlisted keys rejected",
            "name" not in bad_san
            and "secret_note" not in bad_san
            and bad_san.get("areas") == ["Gulshan-e-Iqbal"],
            f"bad_san={bad_san}",
        )

        # 3. 91-day-old profile is automatically dropped
        customer_memory.save_profile_fields(
            "U_OLD91",
            {"name": "Old Name", "listing": "sale", "updated_at": time.time() - (91 * 86400)},
        )
        old_loaded = customer_memory.load_profile("U_OLD91")
        check("91-day-old profile is expired and deleted", old_loaded is None, f"loaded={old_loaded}")

        # 4. Restarted bot knows profile, adds hint to model input only (NOT history or logs)
        rec_models2 = _RecordingModels()
        rec_models2.calls = 1  # return text cleanly without extra search tool call
        bot2 = slack_bot.SlackDeskBot(
            gemini_client=type("GC2", (), {"models": rec_models2})(),
            gemini_tools=[],
            desk_token="tok",
        )
        reloaded_prof = customer_memory.load_profile("U_MEM")
        bot2.handle_user_message("dm:U_MEM", "wahi jo pehle", user_id="U_MEM")
        bot2_prompt = rec_models2.seen_inputs[-1]
        saved_hist_texts = [p.text for c in bot2.histories.get("dm:U_MEM", []) for p in c.parts]
        conv_state = durable.load_state("slack_conversations", "dm:U_MEM") or {}
        conv_hist_blob = json.dumps(conv_state)
        chat_id_mem = bot2.chat_sessions["dm:U_MEM"][0]
        chat_file_blob = (temp_chats / f"{chat_id_mem}.json").read_text(encoding="utf-8")

        check(
            "Profile hint added only when profile exists, survives restart, never saved in history/chats",
            no_hint_before
            and reloaded_prof is not None
            and "Known from earlier (use only to save the customer's time; ask to confirm; never mention it to anyone else):" in bot2_prompt
            and "Clifton" in bot2_prompt
            and all("Known from earlier" not in t for t in saved_hist_texts)
            and "Known from earlier" not in conv_hist_blob
            and "Known from earlier" not in chat_file_blob,
            f"hint_present={'Known from earlier' in bot2_prompt}",
        )

        # User with NO profile does NOT get hint
        rec_models_none = _RecordingModels()
        rec_models_none.calls = 1
        bot_none = slack_bot.SlackDeskBot(
            gemini_client=type("GC3", (), {"models": rec_models_none})(),
            gemini_tools=[],
            desk_token="tok",
        )
        bot_none.handle_user_message("dm:U_NOPROF", "hello", user_id="U_NOPROF")
        check(
            "User without profile receives no Known-from-earlier hint",
            "Known from earlier" not in rec_models_none.seen_inputs[-1],
        )

        # 5. "Forget me": erases profile, history, chats, pending drafts, linked_customers;
        # keeps booking rows; blocks future follow-ups; NEVER calls the model.
        t_fu = datetime(2026, 12, 22, 10, 0, 0, tzinfo=TZ)
        fu_row = followups.enqueue_draft(
            chat_id_mem,
            "slack",
            "Bilal Khan",
            "U_MEM",
            ["Clifton"],
            "Property 109 viewing?",
            now=t_fu,
        )
        assert fu_row is not None
        assert guards.LINKED_CUSTOMERS_FILE.exists()
        assert "U_MEM" in json.loads(guards.LINKED_CUSTOMERS_FILE.read_text(encoding="utf-8"))

        calls_before_forget = rec_models2.calls
        forget_reply = bot2.handle_user_message("dm:U_MEM", "mujhe bhool jao please, forget me", user_id="U_MEM")
        calls_after_forget = rec_models2.calls

        # Attempt to create another follow-up afterwards -> must fail/skip (do-not-contact)
        after_forget_chat = {
            "chat_id": "CH-AFTERFGT",
            "channel": "slack",
            "contact_ref": "U_MEM",
            "customer_name": "Guest",
            "started_at": (t_fu - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
            "last_activity": (t_fu - timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S"),
            "properties": ["109"],
            "actions": [],
            "had_error": False,
            "messages": [
                {"role": "user", "content": "hello", "time": (t_fu - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")},
                {"role": "assistant", "content": "Property 109 Clifton?", "time": (t_fu - timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S"), "tools": []},
            ],
        }
        elig_after, reason_after, _, _ = followups.evaluate_chat_eligibility(after_forget_chat, now=t_fu)

        prof_after_forget = customer_memory.load_profile("U_MEM")
        conv_after_forget = durable.load_state("slack_conversations", "dm:U_MEM")
        chats_remaining = [
            p for p in temp_chats.glob("CH-*.json")
            if json.loads(p.read_text(encoding="utf-8")).get("contact_ref") == "U_MEM"
        ]
        fu_after = next(r for r in followups.load_followups() if r["followup_id"] == fu_row["followup_id"])
        linked_after = json.loads(guards.LINKED_CUSTOMERS_FILE.read_text(encoding="utf-8"))
        with open(temp_viewings, mode="r", encoding="utf-8") as f:
            viewings_kept = [r for r in csv.DictReader(f) if r["booking_id"] == "PT-MEM111"]
        fu_log_text = followups.FOLLOWUP_LOG_CSV.read_text(encoding="utf-8")

        check(
            "'Forget me' erases all user data without calling Gemini, preserves bookings, blocks follow-ups",
            calls_after_forget == calls_before_forget
            and "Your upcoming viewing stays on our agent's list until it takes place" in forget_reply
            and prof_after_forget is None
            and conv_after_forget is None
            and len(chats_remaining) == 0
            and fu_after["status"] == "cancelled"
            and fu_after["draft"] == ""
            and fu_after["final_text"] == ""
            and "U_MEM" not in linked_after
            and len(viewings_kept) == 1
            and not elig_after
            and reason_after == "customer_opted_out"
            and "forgotten,customer,forget_me" in fu_log_text
            and "U_MEM" not in fu_log_text,
            f"model_calls_diff={calls_after_forget - calls_before_forget}, reason_after={reason_after}, viewings={len(viewings_kept)}",
        )

    finally:
        agent.BASE_DIR = orig_base
        agent.PROPERTIES_CSV = orig_props
        agent.AGENTS_CSV = orig_agents
        agent.AGENT_SLOTS_CSV = orig_slots
        agent.VIEWINGS_CSV = orig_viewings
        agent.VIEWINGS_OLD_CSV = orig_viewings_old
        agent.STAFF_ALERTS_LOG = orig_alerts
        chat_log.CHAT_DIR = orig_chat_dir
        followups.FOLLOWUPS_CSV = orig_fu_csv
        followups.FOLLOWUP_LOG_CSV = orig_fu_log
        guards.GUARD_LOG_FILE = orig_guard_log
        guards.LINKED_CUSTOMERS_FILE = orig_linked
        guards.reset_state()
        slack_bot._call_mcp_tool_async = orig_mcp_call

        if orig_env_state is None:
            os.environ.pop("DURABLE_STATE_DIR", None)
        else:
            os.environ["DURABLE_STATE_DIR"] = orig_env_state
        if orig_env_quiet is None:
            os.environ.pop("FOLLOWUP_QUIET", None)
        else:
            os.environ["FOLLOWUP_QUIET"] = orig_env_quiet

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
