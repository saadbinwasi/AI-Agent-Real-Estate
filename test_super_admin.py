"""
test_super_admin.py - Offline tests for Part A active-agent management, validation,
safe deactivation/reassignment, and hidden deactivated slots.
Zero Streamlit, zero Slack, zero Gemini; verifies real CSV/log/json files remain untouched.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List

import agent
import admin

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
    chat_dir = BASE_DIR / "chat_logs"
    if chat_dir.exists():
        files.extend(sorted(chat_dir.glob("*")))
    return {p: _sha256_file(p) for p in files if p.is_file()}


def _valid_sched(win: str = "10:00-18:00") -> Dict[str, str]:
    return {
        "Mon": win,
        "Tue": win,
        "Wed": win,
        "Thu": win,
        "Fri": win,
        "Sat": win,
        "Sun": "off",
    }


def main() -> int:
    before_hashes = _snapshot_real_files()
    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" ({detail})" if detail else ""))

    tmp_dir = Path(tempfile.mkdtemp(prefix="super_admin_test_"))
    orig_props = agent.PROPERTIES_CSV
    orig_agents = agent.AGENTS_CSV
    orig_slots = agent.AGENT_SLOTS_CSV
    orig_viewings = agent.VIEWINGS_CSV
    orig_alerts = agent.STAFF_ALERTS_LOG
    orig_auth = admin.AGENT_AUTH_FILE
    orig_state = os.environ.get("DURABLE_STATE_DIR")
    orig_owner_pass = os.environ.get("SUPER_ADMIN_PASS")
    orig_bilal_pass = os.environ.get("ADMIN_PASS_BILAL")

    try:
        # Seed isolated temp CSVs
        shutil.copy2(BASE_DIR / "properties.csv", tmp_dir / "properties.csv")
        (tmp_dir / "agents.csv").write_text(
            "agent_name,areas,Mon,Tue,Wed,Thu,Fri,Sat,Sun\n"
            "Hamza,Clifton;DHA Phase 6,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,off\n"
            "Ayesha,North Nazimabad;Bahadurabad,10:00-16:00,10:00-16:00,10:00-16:00,10:00-16:00,10:00-16:00,10:00-16:00,off\n",
            encoding="utf-8",
        )
        (tmp_dir / "viewings.csv").write_text(
            "customer_name,property_id,property_name,viewing_time,booked_at,agent_name,status,booking_id\n",
            encoding="utf-8",
        )
        (tmp_dir / "viewings_log.csv").write_text(
            "logged_at,event,customer_name,property_id,property_name,viewing_time,agent_name,details\n",
            encoding="utf-8",
        )
        (tmp_dir / "staff_alerts.log").write_text("", encoding="utf-8")

        agent.PROPERTIES_CSV = tmp_dir / "properties.csv"
        agent.AGENTS_CSV = tmp_dir / "agents.csv"
        agent.AGENT_SLOTS_CSV = tmp_dir / "agent_slots.csv"
        agent.VIEWINGS_CSV = tmp_dir / "viewings.csv"
        agent.STAFF_ALERTS_LOG = tmp_dir / "staff_alerts.log"
        admin.AGENT_AUTH_FILE = tmp_dir / "agent_auth.json"
        os.environ["DURABLE_STATE_DIR"] = str(tmp_dir / "state")
        os.environ["SUPER_ADMIN_PASS"] = "owner-secret-123"
        os.environ.pop("ADMIN_PASS_BILAL", None)

        agent.ensure_slots(14)

        # 1. Invalid areas & invalid schedules fail in add_agent & update_agent without changing agents.csv
        agents_before = (tmp_dir / "agents.csv").read_text(encoding="utf-8")
        r_empty_area = agent.add_agent("Bilal", " ; ", _valid_sched())
        r_bad_fmt = agent.add_agent("Bilal", "Clifton", {**_valid_sched(), "Mon": "9am-5pm"})
        r_bad_order = agent.add_agent("Bilal", "Clifton", {**_valid_sched(), "Tue": "18:00-10:00"})
        r_bad_eq = agent.add_agent("Bilal", "Clifton", {**_valid_sched(), "Wed": "12:00-12:00"})
        r_upd_bad = agent.update_agent("Hamza", "", _valid_sched())
        r_upd_bad_sched = agent.update_agent("Hamza", "Clifton", {**_valid_sched(), "Fri": "25:00-26:00"})
        agents_after_invalid = (tmp_dir / "agents.csv").read_text(encoding="utf-8")
        check(
            "Invalid areas & schedules rejected cleanly in add_agent() and update_agent()",
            all(r["status"] == "error" for r in (r_empty_area, r_bad_fmt, r_bad_order, r_bad_eq, r_upd_bad, r_upd_bad_sched))
            and agents_before == agents_after_invalid,
        )

        # 2. Duplicate name (different case) rejected without altering existing Hamza
        r_dup = agent.add_agent("hamza", "Bahria Town", _valid_sched())
        hamza_row = next(a for a in agent.load_agents() if a["agent_name"] == "Hamza")
        check(
            "Duplicate agent name ('hamza') rejected without overwriting Hamza",
            r_dup["status"] == "error"
            and "already exists" in r_dup["message"].lower()
            and "Clifton" in hamza_row["areas"],
            f"r_dup={r_dup}",
        )

        # 3. Book an upcoming viewing with Ayesha (North Nazimabad, Property 103)
        # Pick next weekday (Mon-Sat) tomorrow or +1/+2 days so it's in Ayesha's 10:00-16:00 window
        target_dt = datetime.now() + timedelta(days=1)
        while target_dt.strftime("%a") == "Sun":
            target_dt += timedelta(days=1)
        date_str = target_dt.strftime("%Y-%m-%d")
        viewing_time = f"{date_str} 12:00"

        r_book = agent.book_viewing("Zainab", "103", viewing_time, dry_run=False)
        check(
            "Initial booking with Ayesha succeeds",
            r_book["status"] == "success" and r_book["agent_name"] == "Ayesha",
            f"r_book={r_book}",
        )

        # 4. Deactivating Ayesha with NO replacement covering North Nazimabad is BLOCKED
        r_block = agent.deactivate_agent_safely("Ayesha")
        ayesha_row = next(a for a in agent.load_agents() if a["agent_name"] == "Ayesha")
        check(
            "Deactivating Ayesha without replacement is blocked cleanly",
            r_block["status"] == "blocked"
            and len(r_block.get("unassigned", [])) == 1
            and agent.is_agent_active(ayesha_row),
            f"r_block={r_block}",
        )

        # 5. Add Bilal covering North Nazimabad + edit Bilal, then deactivate Ayesha -> auto-reassigns!
        r_add = agent.add_agent("Bilal", "North Nazimabad", _valid_sched("10:00-18:00"))
        r_upd = agent.update_agent("Bilal", "North Nazimabad;Bahadurabad", _valid_sched("10:00-17:00"))
        bilal_slots = agent.free_slots_for("Bilal", date_str)
        check(
            "Adding and updating new agent Bilal generates active slots",
            r_add["status"] == "success" and r_upd["status"] == "success" and len(bilal_slots) > 0,
        )

        r_deact = agent.deactivate_agent_safely("Ayesha")
        reassigned = r_deact.get("reassigned", [])
        ayesha_after = next(a for a in agent.load_agents() if a["agent_name"] == "Ayesha")
        check(
            "Deactivating Ayesha auto-reassigns Zainab's booking to Bilal",
            r_deact["status"] == "success"
            and not agent.is_agent_active(ayesha_after)
            and len(reassigned) == 1
            and reassigned[0]["old_agent"] == "Ayesha"
            and reassigned[0]["new_agent"] == "Bilal"
            and reassigned[0]["customer_name"] == "Zainab",
            f"reassigned={reassigned}",
        )

        # 6. Deactivated Ayesha's free slots are hidden everywhere; deactivating Bilal blocks new bookings
        ayesha_free = agent.free_slots_for("Ayesha", date_str)
        check(
            "Deactivated Ayesha has zero visible free slots",
            ayesha_free == [] and "Ayesha" not in agent.agents_for_area("North Nazimabad"),
            f"ayesha_free={ayesha_free}",
        )

        # Also deactivate Bilal (after cancelling Zainab's booking so Bilal has 0 bookings)
        bid = r_book["booking_id"]
        agent.cancel_viewing("Zainab", bid, dry_run=False)
        r_deact_bilal = agent.deactivate_agent_safely("Bilal")
        r_find_none = agent.find_free_slots("103", date_str)
        r_dry_none = agent.book_viewing("Ali", "103", f"{date_str} 11:00", dry_run=True)
        r_area_slots = agent.combined_free_slots_for_area("North Nazimabad", date_str)
        check(
            "When all area agents are deactivated, slots are hidden and booking/dry_run fail",
            r_deact_bilal["status"] == "success"
            and r_find_none["status"] == "error"
            and r_dry_none["status"] == "error"
            and r_area_slots == [],
            f"find={r_find_none['status']}, dry={r_dry_none['status']}, area_slots={r_area_slots}",
        )

        # 7. Reactivating Ayesha restores her active status and slots
        r_act = agent.activate_agent("Ayesha")
        ayesha_slots_restored = agent.free_slots_for("Ayesha", date_str)
        r_dry_ok = agent.book_viewing("Ali", "103", f"{date_str} 11:00", dry_run=True)
        check(
            "Reactivating Ayesha restores active status, free slots, and booking pre-check",
            r_act["status"] == "success"
            and len(ayesha_slots_restored) > 0
            and r_dry_ok["status"] == "needs_confirmation",
            f"restored={len(ayesha_slots_restored)}, dry={r_dry_ok['status']}",
        )

        # 8. Admin auth fallback (agent_auth.json), env priority, owner password, and deactivated login block
        admin._save_agent_password("Bilal", "bilal-fallback-pass")
        bilal_row = next(a for a in agent.load_agents() if a["agent_name"] == "Bilal")
        ok_fb, _ = admin._verify_agent_password("Bilal", "bilal-fallback-pass", bilal_row)
        bad_fb, _ = admin._verify_agent_password("Bilal", "wrong", bilal_row)
        ok_deact_login, msg_deact = admin._verify_agent_password("Bilal", "bilal-fallback-pass", {**bilal_row, "active": "false"})
        os.environ["ADMIN_PASS_BILAL"] = "env-override-pass"
        ok_env_prio, _ = admin._verify_agent_password("Bilal", "env-override-pass", {**bilal_row, "active": "true"})
        bad_fb_after_env, _ = admin._verify_agent_password("Bilal", "bilal-fallback-pass", {**bilal_row, "active": "true"})
        check(
            "Admin auth: owner pass, fallback hash, env priority, and deactivated block",
            admin._get_owner_password() == "owner-secret-123"
            and not ok_fb  # bilal_row is currently inactive after step 6
            and not bad_fb
            and not ok_deact_login and "deactivated" in msg_deact.lower()
            and ok_env_prio
            and not bad_fb_after_env,
        )

    finally:
        agent.PROPERTIES_CSV = orig_props
        agent.AGENTS_CSV = orig_agents
        agent.AGENT_SLOTS_CSV = orig_slots
        agent.VIEWINGS_CSV = orig_viewings
        agent.STAFF_ALERTS_LOG = orig_alerts
        admin.AGENT_AUTH_FILE = orig_auth
        if orig_owner_pass is None:
            os.environ.pop("SUPER_ADMIN_PASS", None)
        else:
            os.environ["SUPER_ADMIN_PASS"] = orig_owner_pass
        if orig_bilal_pass is None:
            os.environ.pop("ADMIN_PASS_BILAL", None)
        else:
            os.environ["ADMIN_PASS_BILAL"] = orig_bilal_pass
        if orig_state is None:
            os.environ.pop("DURABLE_STATE_DIR", None)
        else:
            os.environ["DURABLE_STATE_DIR"] = orig_state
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
