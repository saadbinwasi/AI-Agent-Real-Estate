"""
test_schedule_sync.py - Offline tests for agent.ensure_slots() schedule reconciliation.

Runs exclusively on temporary copies of all CSV/log files by re-pointing the
path constants in agent.py, and verifies via SHA-256 that real files are untouched.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple

import agent

BASE_DIR = Path(__file__).resolve().parent

REAL_DATA_FILES = [
    p
    for p in (
        BASE_DIR / "properties.csv",
        BASE_DIR / "agents.csv",
        BASE_DIR / "agent_slots.csv",
        BASE_DIR / "viewings.csv",
        BASE_DIR / "viewings_log.csv",
        BASE_DIR / "viewings_old.csv",
        BASE_DIR / "staff_alerts.log",
    )
    if p.exists()
]


def compute_sha256(filepath: Path) -> str:
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _setup_temp_agent_paths(temp_dir: Path) -> Dict[str, Any]:
    originals = {
        "BASE_DIR": agent.BASE_DIR,
        "PROPERTIES_CSV": agent.PROPERTIES_CSV,
        "VIEWINGS_CSV": agent.VIEWINGS_CSV,
        "VIEWINGS_OLD_CSV": agent.VIEWINGS_OLD_CSV,
        "AGENTS_CSV": agent.AGENTS_CSV,
        "AGENT_SLOTS_CSV": agent.AGENT_SLOTS_CSV,
        "STAFF_ALERTS_LOG": agent.STAFF_ALERTS_LOG,
    }

    for filename in (
        "properties.csv",
        "agents.csv",
        "agent_slots.csv",
        "viewings.csv",
        "viewings_log.csv",
        "viewings_old.csv",
    ):
        src = BASE_DIR / filename
        if src.exists():
            shutil.copyfile(src, temp_dir / filename)

    alerts_src = BASE_DIR / "staff_alerts.log"
    if alerts_src.exists():
        shutil.copyfile(alerts_src, temp_dir / "staff_alerts.log")
    else:
        (temp_dir / "staff_alerts.log").write_text("", encoding="utf-8")

    agent.BASE_DIR = temp_dir
    agent.PROPERTIES_CSV = temp_dir / "properties.csv"
    agent.VIEWINGS_CSV = temp_dir / "viewings.csv"
    agent.VIEWINGS_OLD_CSV = temp_dir / "viewings_old.csv"
    agent.AGENTS_CSV = temp_dir / "agents.csv"
    agent.AGENT_SLOTS_CSV = temp_dir / "agent_slots.csv"
    agent.STAFF_ALERTS_LOG = temp_dir / "staff_alerts.log"
    return originals


def _restore_agent_paths(originals: Dict[str, Any]) -> None:
    for attr, value in originals.items():
        setattr(agent, attr, value)


def _update_agent_day_hours(agent_name: str, day_col: str, new_value: str) -> None:
    with open(agent.AGENTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = [dict(r) for r in reader]

    for r in rows:
        if r.get("agent_name", "").strip().lower() == agent_name.strip().lower():
            r[day_col] = new_value

    with open(agent.AGENTS_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _slots_for_agent_date(agent_name: str, date_str: str) -> Dict[str, Dict[str, str]]:
    return {
        s["time"].strip(): s
        for s in agent.load_slots()
        if s["agent_name"].strip().lower() == agent_name.strip().lower()
        and s["date"].strip() == date_str
    }


def _next_future_weekday(weekday_num: int) -> str:
    today = datetime.now().date()
    for offset in range(1, 14):
        cand = today + timedelta(days=offset)
        if cand.weekday() == weekday_num:
            return cand.strftime("%Y-%m-%d")
    raise RuntimeError(f"Could not find weekday {weekday_num} in next 13 days.")


def main() -> int:
    initial_hashes = {p: compute_sha256(p) for p in REAL_DATA_FILES}
    temp_dir = Path(tempfile.mkdtemp(prefix="schedule_sync_test_"))
    originals = _setup_temp_agent_paths(temp_dir)

    results: List[Tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))

    try:
        target_agent = "Saad"
        gulshan_property_id = "101"  # Gulshan-e-Iqbal (covered by Saad)
        sunday_str = _next_future_weekday(6)
        monday_str = _next_future_weekday(0)

        # Seed Sunday slots first so stale 'free' rows exist before setting Sun='off'
        _update_agent_day_hours(target_agent, "Sun", "14:00-18:00")
        agent.ensure_slots(14)
        seeded_sun = _slots_for_agent_date(target_agent, sunday_str)
        assert all(seeded_sun[t]["status"] == "free" for t in ("14:00", "15:00", "16:00", "17:00")), seeded_sun

        # (1) Set Saad's Sunday to 'off' -> existing free Sunday slots become 'off', unbookable
        _update_agent_day_hours(target_agent, "Sun", "off")
        agent.ensure_slots(14)

        sun_after_off = _slots_for_agent_date(target_agent, sunday_str)
        no_free_sun = not any(s["status"] == "free" for s in sun_after_off.values())
        free_res = agent.find_free_slots(gulshan_property_id, sunday_str)
        book_res = agent.book_viewing("Test Customer", gulshan_property_id, f"{sunday_str} 15:00")
        check1_ok = (
            no_free_sun
            and free_res.get("status") == "success"
            and free_res.get("slots") == []
            and book_res.get("status") == "error"
        )
        record(
            "Sunday set to 'off' closes free slots and blocks booking",
            check1_ok,
            f"statuses={[s['status'] for s in sun_after_off.values()]}, book_status={book_res.get('status')}",
        )

        # (2) Restore Sunday hours -> slots become 'free' again
        _update_agent_day_hours(target_agent, "Sun", "14:00-18:00")
        agent.ensure_slots(14)
        sun_restored = _slots_for_agent_date(target_agent, sunday_str)
        free_after_restore = agent.find_free_slots(gulshan_property_id, sunday_str)
        check2_ok = (
            all(sun_restored[t]["status"] == "free" for t in ("14:00", "15:00", "16:00", "17:00"))
            and len(free_after_restore.get("slots", [])) == 4
        )
        record(
            "Restoring Sunday hours reopens slots to 'free'",
            check2_ok,
            f"slots={free_after_restore.get('slots')}",
        )

        # (3) Booked slot stays 'booked' even when Sunday is turned 'off'
        booked_res = agent.book_viewing("Booked Customer", gulshan_property_id, f"{sunday_str} 15:00")
        _update_agent_day_hours(target_agent, "Sun", "off")
        agent.ensure_slots(14)
        sun_with_booking = _slots_for_agent_date(target_agent, sunday_str)
        check3_ok = (
            booked_res.get("status") == "success"
            and sun_with_booking["15:00"]["status"] == "booked"
            and sun_with_booking["15:00"]["customer_name"] == "Booked Customer"
            and sun_with_booking["14:00"]["status"] == "off"
            and sun_with_booking["16:00"]["status"] == "off"
            and sun_with_booking["17:00"]["status"] == "off"
        )
        record(
            "Already booked slot stays 'booked' when day becomes 'off'",
            check3_ok,
            f"15:00={sun_with_booking['15:00']['status']}, 14:00={sun_with_booking['14:00']['status']}",
        )

        # (4) Shortened hours (14:00-16:00 instead of 14:00-19:00) close only later slots
        # Use a clean Monday row set (remove any pre-existing booked Monday slots in temp copy)
        temp_slots = [
            s for s in agent.load_slots()
            if not (s["agent_name"].strip().lower() == target_agent.lower() and s["date"].strip() == monday_str)
        ]
        agent.save_slots(temp_slots)
        _update_agent_day_hours(target_agent, "Mon", "14:00-19:00")
        agent.ensure_slots(14)
        _update_agent_day_hours(target_agent, "Mon", "14:00-16:00")
        agent.ensure_slots(14)
        mon_short = _slots_for_agent_date(target_agent, monday_str)
        check4_ok = (
            mon_short["14:00"]["status"] == "free"
            and mon_short["15:00"]["status"] == "free"
            and mon_short["16:00"]["status"] == "off"
            and mon_short["17:00"]["status"] == "off"
            and mon_short["18:00"]["status"] == "off"
        )
        mon_summary = {t: mon_short[t]["status"] for t in sorted(mon_short)}
        record(
            "Shortened hours (14:00-16:00) keep 14-15 free and close 16-18",
            check4_ok,
            f"mon_statuses={mon_summary}",
        )
    finally:
        _restore_agent_paths(originals)
        shutil.rmtree(temp_dir, ignore_errors=True)

    final_hashes = {p: compute_sha256(p) for p in REAL_DATA_FILES}
    changed = [p.name for p in REAL_DATA_FILES if initial_hashes[p] != final_hashes[p]]
    record(
        "Real data files unchanged (SHA-256)",
        len(changed) == 0,
        f"checked {len(REAL_DATA_FILES)} files; changed={changed}",
    )

    all_passed = True
    for name, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        if not ok:
            all_passed = False
        print(f"[{tag}] {name}: {detail}")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
