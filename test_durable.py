"""Offline durability tests for durable.py, agent.py, slack_bot.py, followups.py, and followup_worker.py.

Uses temporary copies of CSVs, chat_logs, followups, and a temp DURABLE_STATE_DIR.
Never calls Gemini or Slack, and verifies all real data files via SHA-256.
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

import agent
import chat_log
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


def _next_future_weekday_date(weekday: int = 0) -> str:
    cur = datetime.now().date()
    for offset in range(2, 14):
        cand = cur + timedelta(days=offset)
        if cand.weekday() == weekday:
            return cand.strftime("%Y-%m-%d")
    return (cur + timedelta(days=2)).strftime("%Y-%m-%d")


def main() -> int:
    before_hashes = _snapshot_real_files()
    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_durable_"))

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
    orig_env_crash = os.environ.get("DURABLE_CRASH_AT")
    orig_env_quiet = os.environ.get("FOLLOWUP_QUIET")

    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        tag = "PASS" if ok else "FAIL"
        suffix = f" ({detail})" if detail else ""
        print(f"[{tag}] {name}{suffix}")

    try:
        state_dir = tmp_dir / "state"
        os.environ["DURABLE_STATE_DIR"] = str(state_dir)
        os.environ.pop("DURABLE_CRASH_AT", None)
        os.environ.pop("FOLLOWUP_QUIET", None)

        temp_props = tmp_dir / "properties.csv"
        temp_agents = tmp_dir / "agents.csv"
        temp_slots = tmp_dir / "agent_slots.csv"
        temp_viewings = tmp_dir / "viewings.csv"
        temp_viewings_old = tmp_dir / "viewings_old.csv"
        temp_viewings_log = tmp_dir / "viewings_log.csv"
        temp_alerts = tmp_dir / "staff_alerts.log"
        temp_chats = tmp_dir / "chat_logs"
        temp_chats.mkdir(parents=True, exist_ok=True)

        target_date = _next_future_weekday_date(0)  # Monday (Hamza works 10:00-19:00)
        _write_csv(
            temp_props,
            ["property_id", "area", "type", "listing", "bedrooms", "price_pkr", "status", "listing_url"],
            [
                ["109", "Clifton", "flat", "rent", "3", "220000", "available", "https://www.zameen.com/sample/109"],
                ["101", "Gulshan-e-Iqbal", "flat", "rent", "2", "55000", "available", ""],
            ],
        )
        _write_csv(
            temp_agents,
            ["agent_name", "areas", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            [
                ["Hamza", "Clifton;DHA Phase 6;DHA Phase 7", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "10:00-19:00", "off"],
                ["Saad", "Gulshan-e-Iqbal;Gulistan-e-Jauhar", "14:00-19:00", "14:00-19:00", "14:00-19:00", "14:00-19:00", "14:00-19:00", "11:00-15:00", "off"],
            ],
        )
        _write_csv(
            temp_slots,
            ["agent_name", "date", "time", "status", "customer_name", "property_id", "listing"],
            [],
        )
        _write_csv(
            temp_viewings,
            ["customer_name", "property_id", "property_name", "viewing_time", "booked_at", "agent_name", "status", "booking_id"],
            [],
        )
        _write_csv(
            temp_viewings_log,
            ["logged_at", "event", "customer_name", "property_id", "property_name", "viewing_time", "agent_name", "details"],
            [],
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

        # 1. Failed booking is NOT remembered, so retry succeeds
        fail_res = agent.book_viewing("Sara Khan", "109", f"{target_date} 21:00")
        ok_after_fail = agent.book_viewing("Sara Khan", "109", f"{target_date} 12:00")
        check(
            "Failed booking is not remembered and subsequent valid booking succeeds",
            fail_res.get("status") == "error" and ok_after_fail.get("status") == "success",
            f"fail={fail_res.get('status')}, retry={ok_after_fail.get('status')}",
        )

        # 2. Same booking request twice -> 1 booking and same booking_id
        b1 = agent.book_viewing("Ali Raza", "109", f"{target_date} 15:00")
        b2 = agent.book_viewing("  ali   raza ", "109", f"{target_date} 15:00")
        with open(temp_viewings, mode="r", newline="", encoding="utf-8") as f:
            ali_rows = [r for r in csv.DictReader(f) if r["customer_name"] == "Ali Raza"]
        check(
            "Same booking request twice writes once and returns same booking_id",
            b1.get("status") == "success"
            and b2.get("status") == "success"
            and b1.get("booking_id") == b2.get("booking_id")
            and len(ali_rows) == 1,
            f"bid1={b1.get('booking_id')}, bid2={b2.get('booking_id')}, rows={len(ali_rows)}",
        )

        # Same reschedule twice -> 1 reschedule
        r1 = agent.reschedule_viewing("Ali Raza", b1["booking_id"], f"{target_date} 16:00")
        r2 = agent.reschedule_viewing("Ali Raza", b1["booking_id"], f"{target_date} 16:00")
        check(
            "Same reschedule request twice returns same success without double-write",
            r1.get("status") == "success" and r1 == r2,
            f"r1_status={r1.get('status')}, equal={r1 == r2}",
        )

        # 3. Same cancel request twice -> 1 cancel
        c1 = agent.cancel_viewing("Ali Raza", b1["booking_id"])
        c2 = agent.cancel_viewing("Ali Raza", b1["booking_id"])
        cancelled_logs = [
            line for line in temp_alerts.read_text(encoding="utf-8").splitlines()
            if "[Cancelled]" in line and b1["booking_id"] in line
        ]
        check(
            "Same cancel request twice executes once and returns identical success",
            c1.get("status") == "success"
            and c1 == c2
            and len(cancelled_logs) == 1,
            f"cancel_alerts={len(cancelled_logs)}",
        )

        # 4. Crash after_send -> NOT sent twice on restart, becomes send_unknown
        base_now = datetime(2026, 12, 22, 10, 0, 0, tzinfo=TZ)
        fu_after_send = followups.enqueue_draft(
            "CH-AFTSND", "slack", "Nadia", "U_NADIA", ["Clifton"], "Property 109 is free.", now=base_now
        )
        assert fu_after_send is not None
        fid_send = fu_after_send["followup_id"]
        followups.approve_followup(fid_send, "Property 109 is free.", "Hamza", "Clifton", now=base_now)

        sent_log: List[tuple[str, str]] = []

        def fake_slack_sender(ref: str, txt: str) -> bool:
            sent_log.append((ref, txt))
            return True

        os.environ["DURABLE_CRASH_AT"] = "after_send"
        crashed_after_send = False
        try:
            followup_worker.run_send_pass(now=base_now + timedelta(minutes=1), slack_sender=fake_slack_sender)
        except SystemExit as exc:
            crashed_after_send = exc.code == 3
        finally:
            os.environ.pop("DURABLE_CRASH_AT", None)

        mid_status = next(r for r in followups.load_followups() if r["followup_id"] == fid_send)["status"]
        rec_stats = followup_worker.run_send_pass(now=base_now + timedelta(minutes=2), slack_sender=fake_slack_sender)
        final_send_row = next(r for r in followups.load_followups() if r["followup_id"] == fid_send)
        log_contents = followups.FOLLOWUP_LOG_CSV.read_text(encoding="utf-8")
        check(
            "Crash after_send prevents second send and transitions sending -> send_unknown",
            crashed_after_send
            and mid_status == "sending"
            and len(sent_log) == 1
            and rec_stats["send_unknown"] == 1
            and final_send_row["status"] == "send_unknown"
            and f"{fid_send},send_unknown" in log_contents,
            f"mid={mid_status}, final={final_send_row['status']}, sends={len(sent_log)}",
        )

        # 5. Crash after_claim -> next run resumes from checkpoint and sends once
        fu_after_claim = followups.enqueue_draft(
            "CH-AFTCLM", "slack", "Omer", "U_OMER", ["Clifton"], "Property 109 viewing?", now=base_now
        )
        assert fu_after_claim is not None
        fid_claim = fu_after_claim["followup_id"]
        followups.approve_followup(fid_claim, "Property 109 viewing?", "Hamza", "Clifton", now=base_now)

        sent_claim_log: List[tuple[str, str]] = []

        def fake_slack_claim(ref: str, txt: str) -> bool:
            sent_claim_log.append((ref, txt))
            return True

        os.environ["DURABLE_CRASH_AT"] = "after_claim"
        crashed_after_claim = False
        try:
            followup_worker.run_send_pass(now=base_now + timedelta(minutes=3), slack_sender=fake_slack_claim)
        except SystemExit as exc:
            crashed_after_claim = exc.code == 3
        finally:
            os.environ.pop("DURABLE_CRASH_AT", None)

        status_mid_claim = next(r for r in followups.load_followups() if r["followup_id"] == fid_claim)["status"]
        sends_mid_claim = len(sent_claim_log)
        cp_after_claim = durable.load_state("followup_checkpoints", fid_claim)
        claim_stats_2 = followup_worker.run_send_pass(now=base_now + timedelta(minutes=4), slack_sender=fake_slack_claim)
        final_claim_row = next(r for r in followups.load_followups() if r["followup_id"] == fid_claim)
        check(
            "Crash after_claim leaves item approved and next run sends it once",
            crashed_after_claim
            and sends_mid_claim == 0
            and status_mid_claim == "approved"
            and (cp_after_claim or {}).get("step") == "claimed"
            and claim_stats_2["sent"] == 1
            and len(sent_claim_log) == 1
            and final_claim_row["status"] == "sent",
            f"cp={cp_after_claim}, sends={len(sent_claim_log)}, status={final_claim_row['status']}",
        )

        # 6. Slack history, chat_id, started_at, customer_name survive restart & write same chat file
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
                self.candidates = [_FakeCand({"role": "model", "text": text})] if text else []

        class _FakeModels:
            def __init__(self) -> None:
                self.calls = 0
                self.last_contents_len = 0

            def generate_content(self, **kwargs: Any) -> Any:
                self.calls += 1
                self.last_contents_len = len(kwargs.get("contents") or [])
                if self.calls == 1:
                    return _FakeResp(
                        function_calls=[_FakeFC("desk_search_properties", {"area": "Gulshan-e-Iqbal", "listing": "rent"})]
                    )
                return _FakeResp(text="Property 101 Gulshan mein available hai.")

        async def _fake_mcp(_url: str, _token: str, _tool: str, _args: Dict[str, Any]) -> Dict[str, Any]:
            return {"status": "success", "properties": [{"property_id": "101"}]}

        slack_bot._call_mcp_tool_async = _fake_mcp

        class _FakeClient1:
            def __init__(self) -> None:
                self.models = _FakeModels()

        bot1 = slack_bot.SlackDeskBot(gemini_client=_FakeClient1(), gemini_tools=[], desk_token="tok")
        bot1.handle_user_message("dm:U_DUR", "Gulshan flat dikhao, phone 0300-1234567", user_id="U_DUR", customer_name="Zain")
        chat_id_1, started_1 = bot1.chat_sessions["dm:U_DUR"]

        # Restart: create brand new SlackDeskBot instance
        class _SimpleModels2:
            def __init__(self) -> None:
                self.last_contents_len = 0

            def generate_content(self, **kwargs: Any) -> Any:
                self.last_contents_len = len(kwargs.get("contents") or [])
                return _FakeResp(text="Property 101 ki viewing kal 4 PM par mil sakti hai.")

        client2 = type("C2", (), {"models": _SimpleModels2()})()
        bot2 = slack_bot.SlackDeskBot(gemini_client=client2, gemini_tools=[], desk_token="tok")
        reloaded_tuple = bot2.chat_sessions.get("dm:U_DUR")
        reloaded_name = bot2.customer_names.get("dm:U_DUR")
        reloaded_hist_len = len(bot2.histories.get("dm:U_DUR", []))

        bot2.handle_user_message("dm:U_DUR", "Kal 4 PM theek hai", user_id="U_DUR")
        same_chat_files = list(temp_chats.glob("CH-*.json"))
        saved_json = json.loads((temp_chats / f"{chat_id_1}.json").read_text(encoding="utf-8"))
        check(
            "Restarted Slack bot reloads redacted history, chat_id, name and appends to same chat file",
            reloaded_tuple == (chat_id_1, started_1)
            and reloaded_name == "Zain"
            and reloaded_hist_len == 2
            and client2.models.last_contents_len == 3
            and len(same_chat_files) == 1
            and saved_json.get("message_count") == 4
            and "0300-1234567" not in saved_json["messages"][0]["content"],
            f"files={len(same_chat_files)}, msgs={saved_json.get('message_count')}, hist={reloaded_hist_len}",
        )

        # 7. Old history entry (>48h) dropped on reload
        old_ts = time.time() - (49 * 3600)
        fresh_ts = time.time() - 60
        durable.save_state(
            "slack_conversations",
            "dm:U_OLD",
            {
                "chat_id": "CH-OLD99",
                "started_at": "2026-12-19 10:00:00",
                "customer_name": "OldUser",
                "history": [
                    {"role": "user", "text": "very old msg", "ts": old_ts},
                    {"role": "model", "text": "very old reply", "ts": old_ts + 5},
                    {"role": "user", "text": "fresh msg", "ts": fresh_ts},
                    {"role": "model", "text": "fresh reply", "ts": fresh_ts + 5},
                ],
            },
        )
        bot3 = slack_bot.SlackDeskBot(gemini_client=client2, gemini_tools=[], desk_token="tok")
        kept_texts = [p.text for c in bot3.histories.get("dm:U_OLD", []) for p in c.parts]
        check(
            "History entries older than 48h are dropped on reload",
            kept_texts == ["fresh msg", "fresh reply"],
            f"kept={kept_texts}",
        )

        # 8. Redelivered Slack event ignored across restart
        first_claim = bot1.mark_event_seen("C123", "1700000001.000100", event_id="Ev999")
        same_proc_dup = bot1.mark_event_seen("C123", "1700000001.000100", event_id="Ev999")
        after_restart_dup = bot3.mark_event_seen("C123", "1700000001.000100", event_id="Ev999")
        check(
            "Redelivered Slack event is ignored across restart",
            first_claim is True and same_proc_dup is False and after_restart_dup is False,
            f"first={first_claim}, same_dup={same_proc_dup}, restart_dup={after_restart_dup}",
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
        if orig_env_crash is None:
            os.environ.pop("DURABLE_CRASH_AT", None)
        else:
            os.environ["DURABLE_CRASH_AT"] = orig_env_crash
        if orig_env_quiet is None:
            os.environ.pop("FOLLOWUP_QUIET", None)
        else:
            os.environ["FOLLOWUP_QUIET"] = orig_env_quiet

        shutil.rmtree(tmp_dir, ignore_errors=True)

    after_hashes = _snapshot_real_files()
    check(
        "Real CSVs, logs, and chat_logs unchanged by SHA-256",
        before_hashes == after_hashes,
        f"verified {len(before_hashes)} files",
    )

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"Summary: {passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
