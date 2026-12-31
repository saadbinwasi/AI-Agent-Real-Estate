"""
agent.py - Tool functions and CSV data helpers for Prime Time Properties viewing agent.

This file holds ONLY:
1. CSV helper functions to read and update properties.csv and viewings.csv.
2. The search_properties tool function.
3. The book_viewing tool function (with input validation and human-in-the-loop approval).
4. Entry point to launch the chat by calling run_chat() from brain.py.
"""

import csv
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import durable

# Base directory for resolving file paths reliably
BASE_DIR = Path(__file__).resolve().parent
PROPERTIES_CSV = BASE_DIR / "properties.csv"
VIEWINGS_CSV = BASE_DIR / "viewings.csv"
VIEWINGS_OLD_CSV = BASE_DIR / "viewings_old.csv"
AGENTS_CSV = BASE_DIR / "agents.csv"
AGENT_SLOTS_CSV = BASE_DIR / "agent_slots.csv"
STAFF_ALERTS_LOG = BASE_DIR / "staff_alerts.log"

# Price tolerance range for finding similar properties (20% above or below)
SIMILAR_PRICE_RANGE = 0.20

# Office hours are 10 AM to 7 PM and a viewing takes about one hour,
# so the earliest viewing starts at 10:00 and the latest starts at 18:00 (6 PM).
VIEWING_FIRST_START = "10:00"
VIEWING_LAST_START = "18:00"
VIEWING_TIME_FORMAT = "%Y-%m-%d %H:%M"

# Booking ID generator settings (PT-XXXXXX)
BOOKING_ID_PREFIX = "PT-"
BOOKING_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
BOOKING_ID_LENGTH = 6
VIEWINGS_FIELDNAMES = [
    "customer_name",
    "property_id",
    "property_name",
    "viewing_time",
    "booked_at",
    "agent_name",
    "status",
    "booking_id",
]
NOT_FOUND_BOOKING_MSG = (
    "No future booked viewing found for that name and booking ID. "
    "Please confirm your full name and booking ID."
)

# Names Gemini sometimes makes up when the customer has not given a real name
PLACEHOLDER_NAMES = {
    "customer", "unknown", "user", "guest", "client", "name", "n/a", "na", "none",
    "null", "test", "anonymous", "customer name", "your name", "unknown customer",
}


# ==============================================================================
# Viewing Time Helpers
# ==============================================================================

def format_viewing_time(dt: datetime) -> str:
    """Readable text saved in viewings.csv and shown to staff, e.g. 'Mon 23 Nov 2026 - 4:00 PM'."""
    hour12 = dt.hour % 12 or 12
    am_pm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b %Y')} - {hour12}:{dt.minute:02d} {am_pm}"


def make_property_name(prop: Dict[str, Any]) -> str:
    """Readable property name built from properties.csv, e.g. 'DHA Phase 6 - 2 Bed Flat (Rent)'."""
    ptype = str(prop.get("type", "")).strip()
    listing = str(prop.get("listing", "")).strip().title()
    bedrooms = prop.get("bedrooms", 0)
    if ptype.lower() == "plot" and str(bedrooms).strip() in ("0", ""):
        return f"{prop['area']} - Plot ({listing})"
    return f"{prop['area']} - {bedrooms} Bed {ptype.title()} ({listing})"


def validate_viewing_time(viewing_time: str) -> Tuple[Optional[datetime], Optional[str]]:
    """
    Checks viewing_time is exactly 'YYYY-MM-DD HH:MM' (24-hour), not in the past,
    and inside office viewing hours. Returns (datetime, None) if valid,
    or (None, error_message) if not.
    """
    try:
        dt = datetime.strptime(str(viewing_time).strip(), VIEWING_TIME_FORMAT)
    except ValueError:
        return None, (
            "viewing_time must be exactly YYYY-MM-DD HH:MM in 24-hour time, for example "
            "2026-11-23 16:00. Ask the customer for the exact date and the time (AM or PM)."
        )

    if dt <= datetime.now():
        return None, "That date and time has already passed. Ask the customer for a future date and time."

    first = datetime.strptime(VIEWING_FIRST_START, "%H:%M").time()
    last = datetime.strptime(VIEWING_LAST_START, "%H:%M").time()
    if not (first <= dt.time() <= last):
        return None, (
            "Viewings run from 10 AM to 7 PM and the last viewing starts at 6 PM. "
            "Offer the customer a time between 10 AM and 6 PM."
        )

    return dt, None


# ==============================================================================
# CSV Helper Functions
# ==============================================================================

def load_properties() -> List[Dict[str, Any]]:
    """
    Read all rows from properties.csv into a list of dictionaries.
    Parses bedrooms, price_pkr, and optional size_sqft/bathrooms to integers when numeric.
    Preserves backward compatibility when optional columns (listing_url, size_sqft,
    bathrooms, listing_id) are absent.
    """
    if not PROPERTIES_CSV.exists():
        raise FileNotFoundError(f"properties.csv not found at {PROPERTIES_CSV}")

    properties = []
    with open(PROPERTIES_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bedrooms_raw = str(row.get("bedrooms", "") or "").strip()
            price_raw = str(row.get("price_pkr", "") or "").strip()
            listing_url_raw = str(row.get("listing_url", "") or "").strip()
            size_raw = str(row.get("size_sqft", "") or "").strip()
            bath_raw = str(row.get("bathrooms", "") or "").strip()
            listing_id_raw = str(row.get("listing_id", "") or "").strip()

            prop: Dict[str, Any] = {
                "property_id": str(row.get("property_id", "") or "").strip(),
                "area": str(row.get("area", "") or "").strip(),
                "type": str(row.get("type", "") or "").strip().lower(),
                "listing": str(row.get("listing", "") or "").strip().lower(),
                "bedrooms": int(bedrooms_raw) if bedrooms_raw.isdigit() else bedrooms_raw,
                "price_pkr": int(price_raw) if price_raw.isdigit() else price_raw,
                "status": str(row.get("status", "") or "").strip().lower(),
                "listing_url": listing_url_raw,
            }
            if size_raw:
                prop["size_sqft"] = int(size_raw) if size_raw.isdigit() else size_raw
            else:
                prop["size_sqft"] = ""
            if bath_raw:
                prop["bathrooms"] = int(bath_raw) if bath_raw.isdigit() else bath_raw
            else:
                prop["bathrooms"] = ""
            prop["listing_id"] = listing_id_raw
            properties.append(prop)
    return properties


def save_properties(properties: List[Dict[str, Any]]) -> None:
    """
    Write the complete list of property dictionaries back to properties.csv.
    Preserves all columns including listing_url, size_sqft, bathrooms, and listing_id.
    """
    fieldnames = [
        "property_id",
        "area",
        "type",
        "listing",
        "bedrooms",
        "price_pkr",
        "status",
        "listing_url",
        "size_sqft",
        "bathrooms",
        "listing_id",
    ]
    with open(PROPERTIES_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for prop in properties:
            writer.writerow({
                "property_id": prop["property_id"],
                "area": prop["area"],
                "type": prop["type"],
                "listing": prop["listing"],
                "bedrooms": prop["bedrooms"],
                "price_pkr": prop["price_pkr"],
                "status": prop["status"],
                "listing_url": prop.get("listing_url", ""),
                "size_sqft": prop.get("size_sqft", ""),
                "bathrooms": prop.get("bathrooms", ""),
                "listing_id": prop.get("listing_id", ""),
            })


def notify_staff(text: str) -> None:
    """
    Appends an alert line with timestamp to staff_alerts.log and prints nothing to console.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(STAFF_ALERTS_LOG, mode="a", encoding="utf-8") as f:
        f.write(f"[{timestamp}] {text}\n")


def generate_booking_id(existing_ids: Optional[set[str]] = None) -> str:
    """Generate a unique booking ID like PT-7K2M9Q checked against existing IDs."""
    taken = {str(x).strip().upper() for x in (existing_ids or set()) if str(x).strip()}
    while True:
        code = "".join(secrets.choice(BOOKING_ID_ALPHABET) for _ in range(BOOKING_ID_LENGTH))
        candidate = f"{BOOKING_ID_PREFIX}{code}"
        if candidate not in taken:
            return candidate


def load_viewings() -> List[Dict[str, str]]:
    """
    Read viewings.csv and ensure every row has a unique booking_id.
    Adds the booking_id column and backfills any missing IDs once without altering other fields.
    """
    if not VIEWINGS_CSV.exists() or VIEWINGS_CSV.stat().st_size == 0:
        return []

    with open(VIEWINGS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        orig_fieldnames = list(reader.fieldnames or [])
        rows = [dict(r) for r in reader]

    if "agent_name" not in orig_fieldnames:
        return rows

    fieldnames = list(orig_fieldnames)
    changed = False
    if "booking_id" not in fieldnames:
        fieldnames.append("booking_id")
        changed = True

    existing_ids = {
        str(r.get("booking_id", "")).strip().upper()
        for r in rows
        if str(r.get("booking_id", "")).strip()
    }

    for r in rows:
        cur_id = str(r.get("booking_id", "")).strip()
        if not cur_id:
            new_id = generate_booking_id(existing_ids)
            existing_ids.add(new_id)
            r["booking_id"] = new_id
            changed = True

    if changed:
        with open(VIEWINGS_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    return rows


def update_viewings_status(customer_name: str, booking_id: str, old_status: str, new_status: str) -> bool:
    """
    Updates the matching row in viewings.csv (by customer_name + booking_id) from old_status to new_status.
    """
    rows = load_viewings()
    if not rows:
        return False

    with open(VIEWINGS_CSV, mode="r", encoding="utf-8") as f:
        fieldnames = list(csv.DictReader(f).fieldnames or VIEWINGS_FIELDNAMES)

    clean_name = customer_name.strip().lower()
    clean_bid = str(booking_id).strip().upper()

    # Search from the bottom to update the latest matching row
    accepted = {"booked", "rescheduled"} if old_status.lower() == "booked" else {old_status.lower()}
    match_index = None
    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        if (
            r.get("customer_name", "").strip().lower() == clean_name
            and str(r.get("booking_id", "")).strip().upper() == clean_bid
            and r.get("status", "").strip().lower() in accepted
        ):
            match_index = i
            break

    if match_index is not None:
        rows[match_index]["status"] = new_status
        with open(VIEWINGS_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        return True
    return False


def log_viewing_event(
    event,
    customer_name,
    property_id,
    property_name,
    viewing_time,
    agent_name,
    details="",
    booking_id="",
):
    """
    History file: one line for every booking, reschedule and cancel in viewings_log.csv.
    Lines are only added, never changed. A problem here must never break a booking.
    """
    try:
        log_path = VIEWINGS_CSV.with_name("viewings_log.csv")
        header = ["logged_at", "event", "customer_name", "property_id", "property_name", "viewing_time", "agent_name", "details"]
        is_new = (not log_path.exists()) or log_path.stat().st_size == 0
        detail_parts = [str(details).strip()] if str(details or "").strip() else []
        if str(booking_id or "").strip():
            detail_parts.append(f"booking_id={str(booking_id).strip()}")
        combined_details = " | ".join(detail_parts)
        with open(log_path, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if is_new:
                writer.writerow(header)
            writer.writerow([
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                event,
                str(customer_name).strip(),
                str(property_id).strip(),
                property_name,
                str(viewing_time).strip(),
                str(agent_name).strip(),
                combined_details,
            ])
    except Exception:
        pass


def reschedule_viewings_row(customer_name, booking_id, new_viewing_time, new_agent):
    """
    Changes the customer's current 'booked' row in viewings.csv IN PLACE (new time, new agent),
    matched by customer_name + booking_id. Returns the old viewing time text, or None if no such row exists.
    """
    rows = load_viewings()
    if not rows:
        return None
    with open(VIEWINGS_CSV, mode="r", encoding="utf-8") as f:
        fieldnames = list(csv.DictReader(f).fieldnames or VIEWINGS_FIELDNAMES)
    clean_name = str(customer_name).strip().lower()
    clean_bid = str(booking_id).strip().upper()
    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        if (
            r.get("customer_name", "").strip().lower() == clean_name
            and str(r.get("booking_id", "")).strip().upper() == clean_bid
            and r.get("status", "").strip().lower() in ("booked", "rescheduled")
        ):
            old_time = r.get("viewing_time", "")
            rows[i]["viewing_time"] = new_viewing_time
            rows[i]["agent_name"] = str(new_agent).strip()
            rows[i]["status"] = "rescheduled"
            with open(VIEWINGS_CSV, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            return old_time
    return None


def append_viewing(
    customer_name: str,
    property_id: str,
    property_name: str,
    viewing_time: str,
    agent_name: str,
    status: str = "booked",
    log_event: bool = True,
    booking_id: Optional[str] = None,
) -> str:
    """
    Append a new booking record to viewings.csv with agent_name, status, and booking_id.
    If viewings.csv has the old header, renames it to viewings_old.csv and starts fresh.
    Returns the booking_id written to the row.
    """
    booked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header = list(VIEWINGS_FIELDNAMES)

    # Check if viewings.csv exists and has the old header (without agent_name)
    if VIEWINGS_CSV.exists() and VIEWINGS_CSV.stat().st_size > 0:
        with open(VIEWINGS_CSV, mode="r", encoding="utf-8") as f:
            first_line = f.readline().strip()
        cols = [c.strip() for c in first_line.split(",")]
        if "agent_name" not in cols:
            # Rename existing viewings.csv to viewings_old.csv
            if VIEWINGS_OLD_CSV.exists():
                VIEWINGS_OLD_CSV.unlink()
            VIEWINGS_CSV.rename(VIEWINGS_OLD_CSV)
            with open(VIEWINGS_CSV, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(header)

    existing_rows = load_viewings()
    existing_ids = {
        str(r.get("booking_id", "")).strip().upper()
        for r in existing_rows
        if str(r.get("booking_id", "")).strip()
    }
    clean_bid = str(booking_id).strip().upper() if booking_id else generate_booking_id(existing_ids)

    if not VIEWINGS_CSV.exists() or VIEWINGS_CSV.stat().st_size == 0:
        with open(VIEWINGS_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
        fieldnames = header
    else:
        with open(VIEWINGS_CSV, mode="r", encoding="utf-8") as f:
            fieldnames = list(csv.DictReader(f).fieldnames or header)

    row_dict = {
        "customer_name": customer_name.strip(),
        "property_id": str(property_id).strip(),
        "property_name": property_name,
        "viewing_time": viewing_time.strip(),
        "booked_at": booked_at,
        "agent_name": agent_name.strip(),
        "status": status.strip(),
        "booking_id": clean_bid,
    }
    with open(VIEWINGS_CSV, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writerow({k: row_dict.get(k, "") for k in fieldnames})

    if log_event:
        log_viewing_event(
            status.strip(),
            customer_name,
            property_id,
            property_name,
            viewing_time,
            agent_name,
            booking_id=clean_bid,
        )

    return clean_bid


# ==============================================================================
# Agent and Slot Helper Functions
# ==============================================================================

def load_agents() -> List[Dict[str, Any]]:
    """
    Read all agent records from agents.csv.
    Contains agent_name, areas (semicolon-separated), and Mon..Sun weekly schedules.
    """
    if not AGENTS_CSV.exists():
        raise FileNotFoundError(f"agents.csv not found at {AGENTS_CSV}")

    agents = []
    with open(AGENTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            agents.append(dict(row))
    return agents


def load_slots() -> List[Dict[str, str]]:
    """
    Read all hourly slots from agent_slots.csv.
    Returns list of dicts with agent_name, date, day, time, status, customer_name, property_id, listing.
    """
    if not AGENT_SLOTS_CSV.exists():
        return []

    slots = []
    with open(AGENT_SLOTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            slots.append(dict(row))
    return slots


def save_slots(slots: List[Dict[str, str]]) -> None:
    """
    Save the list of slots back to agent_slots.csv.
    Preserves all columns in the standard order.
    """
    fieldnames = ["agent_name", "date", "day", "time", "status", "customer_name", "property_id", "listing"]
    with open(AGENT_SLOTS_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for s in slots:
            writer.writerow({
                "agent_name": s.get("agent_name", ""),
                "date": s.get("date", ""),
                "day": s.get("day", ""),
                "time": s.get("time", ""),
                "status": s.get("status", "free"),
                "customer_name": s.get("customer_name", ""),
                "property_id": s.get("property_id", ""),
                "listing": s.get("listing", ""),
            })


def is_agent_active(agent_row: Dict[str, Any]) -> bool:
    """Return True unless agent_row explicitly has active set to false/inactive."""
    val = str((agent_row or {}).get("active", "")).strip().lower()
    return val not in ("false", "0", "no", "inactive")


def active_agent_names() -> List[str]:
    """Return names of all currently active agents from agents.csv."""
    return [
        str(a.get("agent_name", "")).strip()
        for a in load_agents()
        if is_agent_active(a) and str(a.get("agent_name", "")).strip()
    ]


def save_agents(agents: List[Dict[str, Any]]) -> None:
    """Save all agent rows back to agents.csv preserving the active column."""
    fieldnames = ["agent_name", "areas", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "active"]
    with open(AGENTS_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for a in agents:
            row = {col: str(a.get(col, "")).strip() for col in fieldnames}
            row["active"] = "true" if is_agent_active(a) else "false"
            writer.writerow(row)


_DAY_COLS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_TIME_WINDOW_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")


def _validate_agent_payload(
    areas: str,
    schedule: Dict[str, str],
) -> Tuple[Optional[str], List[str], Dict[str, str]]:
    """Validate areas (non-empty) and Mon..Sun schedules ('off' or 24h HH:MM-HH:MM with end > start)."""
    area_parts = [p.strip() for p in str(areas or "").split(";") if p.strip()]
    if not area_parts:
        return "Areas must not be empty.", [], {}

    norm_sched: Dict[str, str] = {}
    for day in _DAY_COLS:
        raw = str((schedule or {}).get(day, "")).strip()
        if raw.lower() == "off":
            norm_sched[day] = "off"
            continue
        m = _TIME_WINDOW_RE.match(raw)
        if not m:
            return f"Invalid schedule for {day}: '{raw}'. Use 'off' or 24-hour HH:MM-HH:MM.", [], {}
        sh, sm, eh, em = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
            return f"Invalid 24-hour time for {day}: '{raw}'.", [], {}
        if (eh * 60 + em) <= (sh * 60 + sm):
            return f"End time must be later than start time for {day}: '{raw}'.", [], {}
        norm_sched[day] = f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"

    return None, area_parts, norm_sched


def add_agent(
    agent_name: str,
    areas: str,
    schedule: Dict[str, str],
    active: bool = True,
) -> Dict[str, Any]:
    """Add a new agent after validating uniqueness, non-empty areas, and Mon..Sun schedules."""
    clean_name = str(agent_name or "").strip()
    if len(clean_name) < 2 or not any(ch.isalpha() for ch in clean_name):
        return {"status": "error", "message": "Agent name is required."}

    agents = load_agents() if AGENTS_CSV.exists() else []
    if any(str(a.get("agent_name", "")).strip().lower() == clean_name.lower() for a in agents):
        return {"status": "error", "message": "An agent with this name already exists."}

    err, area_parts, norm_sched = _validate_agent_payload(areas, schedule)
    if err:
        return {"status": "error", "message": err}

    new_row: Dict[str, Any] = {
        "agent_name": clean_name,
        "areas": ";".join(area_parts),
        **norm_sched,
        "active": "true" if active else "false",
    }
    agents.append(new_row)
    save_agents(agents)
    if active:
        ensure_slots(14)
    return {"status": "success", "agent": new_row}


def update_agent(
    agent_name: str,
    areas: str,
    schedule: Dict[str, str],
) -> Dict[str, Any]:
    """Update an existing agent's areas and Mon..Sun schedule after strict validation."""
    clean_name = str(agent_name or "").strip()
    if not clean_name:
        return {"status": "error", "message": "Agent name is required."}

    agents = load_agents() if AGENTS_CSV.exists() else []
    target = None
    for a in agents:
        if str(a.get("agent_name", "")).strip().lower() == clean_name.lower():
            target = a
            break
    if target is None:
        return {"status": "error", "message": f"Agent '{clean_name}' not found."}

    err, area_parts, norm_sched = _validate_agent_payload(areas, schedule)
    if err:
        return {"status": "error", "message": err}

    target["areas"] = ";".join(area_parts)
    for day in _DAY_COLS:
        target[day] = norm_sched[day]
    save_agents(agents)
    ensure_slots(14)
    return {"status": "success", "agent": dict(target)}


def _matching_active_agents_for_area(area: str, active_agents: List[Dict[str, Any]]) -> List[str]:
    target_area = str(area or "").strip().lower()
    if not target_area:
        return []
    out: List[str] = []
    for a in active_agents:
        areas_list = [x.strip().lower() for x in str(a.get("areas", "")).split(";") if x.strip()]
        if any(target_area == x or target_area in x or x in target_area for x in areas_list):
            out.append(str(a.get("agent_name", "")).strip())
    return out


def deactivate_agent_safely(agent_name: str) -> Dict[str, Any]:
    """
    Deactivate an agent only if all upcoming bookings can be auto-reassigned to other active
    agents covering each property's area at the same date & time. Otherwise block with zero changes.
    """
    clean_name = str(agent_name or "").strip()
    agents = load_agents() if AGENTS_CSV.exists() else []
    target_agent = None
    for a in agents:
        if str(a.get("agent_name", "")).strip().lower() == clean_name.lower():
            target_agent = a
            break
    if target_agent is None:
        return {"status": "error", "message": f"Agent '{clean_name}' not found."}
    if not is_agent_active(target_agent):
        return {"status": "success", "reassigned": [], "message": f"Agent '{clean_name}' is already inactive."}

    now = datetime.now()
    slots = load_slots() if AGENT_SLOTS_CSV.exists() else []
    props_by_id = {str(p.get("property_id", "")).strip(): p for p in load_properties()}
    other_active = [
        a for a in agents
        if is_agent_active(a) and str(a.get("agent_name", "")).strip().lower() != clean_name.lower()
    ]

    upcoming_booked: List[Tuple[datetime, Dict[str, str]]] = []
    for s in slots:
        if str(s.get("agent_name", "")).strip().lower() != clean_name.lower():
            continue
        if str(s.get("status", "")).strip().lower() != "booked":
            continue
        try:
            slot_dt = datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M")
        except (ValueError, KeyError):
            continue
        if slot_dt > now:
            upcoming_booked.append((slot_dt, s))

    claimed_targets: set[Tuple[str, str, str]] = set()
    planned: List[Tuple[datetime, Dict[str, str], Dict[str, str], str]] = []
    unassigned: List[Dict[str, str]] = []

    for slot_dt, old_slot in upcoming_booked:
        pid = str(old_slot.get("property_id", "")).strip()
        prop = props_by_id.get(pid, {})
        area = str(prop.get("area", "")).strip()
        date_s = old_slot.get("date", "").strip()
        time_s = old_slot.get("time", "").strip()
        covering = _matching_active_agents_for_area(area, other_active)

        replacement_slot = None
        replacement_agent = ""
        for cand_name in covering:
            for s in slots:
                s_ag = str(s.get("agent_name", "")).strip()
                key = (s_ag.lower(), s.get("date", "").strip(), s.get("time", "").strip())
                if (
                    s_ag.lower() == cand_name.lower()
                    and s.get("date", "").strip() == date_s
                    and s.get("time", "").strip() == time_s
                    and str(s.get("status", "")).strip().lower() == "free"
                    and key not in claimed_targets
                ):
                    replacement_slot = s
                    replacement_agent = s_ag
                    claimed_targets.add(key)
                    break
            if replacement_slot is not None:
                break

        if replacement_slot is None:
            unassigned.append({
                "customer_name": str(old_slot.get("customer_name", "")).strip(),
                "property_id": pid,
                "viewing_time": format_viewing_time(slot_dt),
                "date": date_s,
                "time": time_s,
            })
        else:
            planned.append((slot_dt, old_slot, replacement_slot, replacement_agent))

    if unassigned:
        return {
            "status": "blocked",
            "unassigned": unassigned,
            "message": (
                f"Cannot deactivate {target_agent['agent_name'].strip()}: "
                f"{len(unassigned)} upcoming booking(s) have no available active replacement."
            ),
        }

    # Commit all reassignments atomically
    reassigned: List[Dict[str, str]] = []
    viewings = load_viewings() if VIEWINGS_CSV.exists() else []
    old_name_canonical = str(target_agent.get("agent_name", "")).strip()

    for slot_dt, old_slot, new_slot, new_agent in planned:
        cust = str(old_slot.get("customer_name", "")).strip()
        pid = str(old_slot.get("property_id", "")).strip()
        listing = str(old_slot.get("listing", "")).strip()
        readable_when = format_viewing_time(slot_dt)

        new_slot["status"] = "booked"
        new_slot["customer_name"] = cust
        new_slot["property_id"] = pid
        new_slot["listing"] = listing

        old_slot["status"] = "off"
        old_slot["customer_name"] = ""
        old_slot["property_id"] = ""
        old_slot["listing"] = ""

        # Update matching row in viewings.csv in place
        matched_bid = ""
        for vr in reversed(viewings):
            if (
                str(vr.get("customer_name", "")).strip().lower() == cust.lower()
                and str(vr.get("property_id", "")).strip() == pid
                and str(vr.get("viewing_time", "")).strip() == readable_when
                and str(vr.get("status", "")).strip().lower() in ("booked", "rescheduled")
            ):
                matched_bid = str(vr.get("booking_id", "")).strip()
                break
        if matched_bid:
            reschedule_viewings_row(cust, matched_bid, readable_when, new_agent)

        prop = props_by_id.get(pid)
        prop_name = make_property_name(prop) if prop else f"Property {pid}"
        log_viewing_event(
            "reassigned",
            cust,
            pid,
            prop_name,
            readable_when,
            new_agent,
            details=f"reassigned from {old_name_canonical} on deactivation",
            booking_id=matched_bid,
        )
        notify_staff(
            f"[Reassigned] {cust} | Property {pid} | {readable_when} | {old_name_canonical} -> {new_agent}"
        )
        reassigned.append({
            "customer_name": cust,
            "property_id": pid,
            "viewing_time": readable_when,
            "old_agent": old_name_canonical,
            "new_agent": new_agent,
            "booking_id": matched_bid,
        })

    target_agent["active"] = "false"
    save_agents(agents)
    save_slots(slots)
    ensure_slots(14)
    return {"status": "success", "reassigned": reassigned}


def activate_agent(agent_name: str) -> Dict[str, Any]:
    """Reactivate a deactivated agent and generate their upcoming free slots."""
    clean_name = str(agent_name or "").strip()
    agents = load_agents() if AGENTS_CSV.exists() else []
    target = None
    for a in agents:
        if str(a.get("agent_name", "")).strip().lower() == clean_name.lower():
            target = a
            break
    if target is None:
        return {"status": "error", "message": f"Agent '{clean_name}' not found."}
    target["active"] = "true"
    save_agents(agents)
    ensure_slots(14)
    return {"status": "success", "agent_name": str(target.get("agent_name", "")).strip()}


def agent_for_area(area: str) -> Optional[str]:
    """
    Finds the first active agent whose areas list contains the specified property area (case-insensitive).
    """
    agents = load_agents()
    target_area = area.strip().lower()
    for a in agents:
        if not is_agent_active(a):
            continue
        areas = [x.strip().lower() for x in a["areas"].split(";") if x.strip()]
        if any(target_area == x or target_area in x or x in target_area for x in areas):
            return a["agent_name"].strip()
    return None


def agents_for_area(area: str) -> List[str]:
    """
    Returns a list of active agent names covering the specified property area (case-insensitive).
    """
    agents = load_agents()
    target_area = area.strip().lower()
    covering = []
    for a in agents:
        if not is_agent_active(a):
            continue
        areas = [x.strip().lower() for x in a["areas"].split(";") if x.strip()]
        if any(target_area == x or target_area in x or x in target_area for x in areas):
            covering.append(a["agent_name"].strip())
    return covering


def combined_free_slots_for_area(area: str, date: str) -> List[str]:
    """
    Returns a sorted, deduplicated list of free slot labels across all agents covering the area on date.
    No agent names are included.
    """
    agent_names = agents_for_area(area)
    slots = load_slots()
    date_clean = str(date).strip()

    free_times = set()
    for s in slots:
        if (
            s["date"].strip() == date_clean
            and s["status"].strip().lower() == "free"
            and any(s["agent_name"].strip().lower() == name.lower() for name in agent_names)
        ):
            free_times.add(s["time"].strip())

    sorted_times = sorted(free_times)
    return [format_slot_label(t) for t in sorted_times]


def format_slot_label(time_str: str) -> str:
    """
    Formats a 24-hour hourly start time like '10:00' to 12-hour range '10:00 AM - 11:00 AM'.
    """
    dt = datetime.strptime(time_str.strip(), "%H:%M")
    end_dt = dt + timedelta(hours=1)
    start_h = dt.hour % 12 or 12
    start_ampm = "AM" if dt.hour < 12 else "PM"
    end_h = end_dt.hour % 12 or 12
    end_ampm = "AM" if end_dt.hour < 12 else "PM"
    return f"{start_h}:{dt.minute:02d} {start_ampm} - {end_h}:{end_dt.minute:02d} {end_ampm}"


def free_slots_for(agent: str, date: str) -> List[str]:
    """
    Returns the free slot labels (e.g. '10:00 AM - 11:00 AM') for an active agent and date (YYYY-MM-DD).
    """
    agent_clean = agent.strip().lower()
    if agent_clean not in {n.lower() for n in active_agent_names()}:
        return []
    slots = load_slots()
    date_clean = str(date).strip()

    free_labels = []
    for s in slots:
        if (
            s["agent_name"].strip().lower() == agent_clean
            and s["date"].strip() == date_clean
            and s["status"].strip().lower() == "free"
        ):
            free_labels.append(format_slot_label(s["time"]))
    return free_labels


def _working_hour_range(sched: str) -> Optional[Tuple[int, int]]:
    """Parse 'HH:MM-HH:MM' into (start_hour, end_hour), or None if 'off' or invalid."""
    clean = str(sched or "off").strip()
    if clean.lower() == "off" or "-" not in clean:
        return None
    try:
        start_part, end_part = clean.split("-", 1)
        return int(start_part.split(":")[0]), int(end_part.split(":")[0])
    except (ValueError, IndexError):
        return None


def ensure_slots(days_ahead: int = 14) -> None:
    """
    Generates missing dated slots in agent_slots.csv for today plus the next 14 days
    and reconciles existing future 'free'/'off' rows with current agents.csv hours.
    Never modifies 'booked' rows or past rows. Writes agent_slots.csv only if changed.
    """
    agents = load_agents()
    existing_slots = load_slots() if AGENT_SLOTS_CSV.exists() else []
    agent_schedules = {ag["agent_name"].strip().lower(): ag for ag in agents}

    # Fast lookup for existing agent-date-time slots to prevent duplicate creation
    existing_keys = {
        (s["agent_name"].strip().lower(), s["date"].strip(), s["time"].strip())
        for s in existing_slots
    }

    now = datetime.now()
    today = now.date()
    new_slots = []

    # Loop through today and the next 'days_ahead' days
    for i in range(days_ahead + 1):
        current_date = today + timedelta(days=i)
        date_str = current_date.strftime("%Y-%m-%d")
        day_name = current_date.strftime("%a")  # Mon, Tue, Wed, etc.

        for ag in agents:
            if not is_agent_active(ag):
                continue
            agent_name = ag["agent_name"].strip()
            hours = _working_hour_range(ag.get(day_name, "off"))
            if hours is None:
                continue
            start_hour, end_hour = hours

            # Create an hourly slot for each hour in the working window
            for h in range(start_hour, end_hour):
                time_str = f"{h:02d}:00"
                slot_dt = datetime(current_date.year, current_date.month, current_date.day, h, 0)
                # Skip slots that have already passed today
                if slot_dt <= now:
                    continue

                key = (agent_name.lower(), date_str, time_str)
                if key not in existing_keys:
                    new_slots.append({
                        "agent_name": agent_name,
                        "date": date_str,
                        "day": day_name,
                        "time": time_str,
                        "status": "free",
                        "customer_name": "",
                        "property_id": "",
                        "listing": "",
                    })
                    existing_keys.add(key)

    changed = bool(new_slots)
    if new_slots:
        existing_slots.extend(new_slots)

    # Reconcile existing future 'free'/'off' rows with current agents.csv hours
    for s in existing_slots:
        cur_status = s.get("status", "").strip().lower()
        if cur_status not in ("free", "off"):
            continue
        try:
            slot_dt = datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M")
        except (ValueError, KeyError):
            continue
        if slot_dt <= now:
            continue

        ag = agent_schedules.get(s.get("agent_name", "").strip().lower())
        hours = (
            _working_hour_range(ag.get(slot_dt.strftime("%a"), "off"))
            if (ag and is_agent_active(ag))
            else None
        )
        in_window = (hours is not None) and (hours[0] <= slot_dt.hour < hours[1]) and (slot_dt.minute == 0)

        if cur_status == "free" and not in_window:
            s["status"] = "off"
            changed = True
        elif cur_status == "off" and in_window:
            s["status"] = "free"
            changed = True

    if changed:
        save_slots(existing_slots)


def build_slot_error(
    requested_time: str,
    reason: str,
    date_str: str,
    area: str,
) -> Dict[str, Any]:
    """
    Shared error helper returned whenever a requested viewing slot is not available.
    Never mentions agent names or whose slot is taken or free.
    Returns combined free slots across all agents covering the area as numbered lines.
    """
    slots_today = combined_free_slots_for_area(area, date_str)
    slots_text_blocks = []

    if slots_today:
        numbered = "\n".join(f"{i+1}. {s}" for i, s in enumerate(slots_today))
        slots_text_blocks.append(f"Available slots on {date_str}:\n{numbered}")
    else:
        # If no free slot today, include next 2 days' free slots
        try:
            req_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            req_date = datetime.now().date()

        next_days_parts = []
        for offset in (1, 2):
            next_d = (req_date + timedelta(days=offset)).strftime("%Y-%m-%d")
            next_slots = combined_free_slots_for_area(area, next_d)
            if next_slots:
                numbered = "\n".join(f"{i+1}. {s}" for i, s in enumerate(next_slots))
                next_days_parts.append(f"Available slots on {next_d}:\n{numbered}")
            else:
                next_days_parts.append(f"No slots available on {next_d}.")
        slots_text_blocks.append(
            f"No slots available on {date_str}.\nAvailable slots for the next 2 days:\n"
            + "\n".join(next_days_parts)
        )

    slots_content = "\n\n".join(slots_text_blocks)
    instruction = "Say politely that this time is not available, show the numbered slots exactly as given, ask which one the customer prefers. Do not mention agents."
    message = (
        f"The requested viewing time '{requested_time}' is not available ({reason}).\n"
        f"{slots_content}\n\n"
        f"Instruction: {instruction}"
    )

    return {
        "status": "error",
        "requested_time": requested_time,
        "reason": reason,
        "free_slots": slots_content,
        "instruction": instruction,
        "message": message,
    }


# ==============================================================================
# Tool 1: search_properties
# ==============================================================================

def search_properties(
    area: Optional[str] = None,
    type: Optional[str] = None,
    listing: Optional[str] = None,
    max_budget: Optional[int] = None,
    property_id: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Reads properties.csv and returns matching properties with status 'available'.
    All parameters are optional. If a booked property is queried, its details
    and similar available alternatives are included in the return dictionary.
    Returns an error dictionary instead of crashing if any error occurs.
    """
    try:
        properties = load_properties()

        # Parse and sanitize max_budget input
        parsed_budget = None
        if max_budget is not None:
            try:
                # Handle possible string numbers with commas
                sanitized_budget = str(max_budget).replace(",", "").strip()
                parsed_budget = int(float(sanitized_budget))
            except ValueError:
                return {
                    "status": "error",
                    "message": f"Invalid budget value '{max_budget}'. Budget must be a numeric value in PKR.",
                }

        matching_available = []
        matching_booked = []

        for p in properties:
            # Filter by specific property_id if provided
            if property_id is not None and str(p["property_id"]).lower() != str(property_id).strip().lower():
                continue

            # Filter by area (case-insensitive substring match to handle variations)
            if area is not None and area.strip().lower() not in p["area"].lower():
                continue

            # Filter by type (flat, house, portion)
            if type is not None and type.strip().lower() != p["type"]:
                continue

            # Filter by listing (rent or sale)
            if listing is not None and listing.strip().lower() != p["listing"]:
                continue

            # Filter by budget limit in PKR
            if parsed_budget is not None and isinstance(p["price_pkr"], int):
                if p["price_pkr"] > parsed_budget:
                    continue

            # Separate into available and booked lists
            if p["status"] == "available":
                matching_available.append(p)
            else:
                matching_booked.append(p)

        # If a requested property is booked, find similar available properties based on rules
        similar_available = []
        # (only when the customer asked for one exact property ID; area searches never show booked ones)
        if property_id is not None and not matching_available and matching_booked:
            booked_prop = matching_booked[0]
            booked_listing = booked_prop.get("listing", "").strip().lower()
            booked_price = booked_prop.get("price_pkr")
            booked_area = booked_prop.get("area", "").strip().lower()
            booked_type = booked_prop.get("type", "").strip().lower()

            if isinstance(booked_price, (int, float)):
                # Calculate the 20% price boundary using SIMILAR_PRICE_RANGE
                min_price = booked_price * (1.0 - SIMILAR_PRICE_RANGE)
                max_price = booked_price * (1.0 + SIMILAR_PRICE_RANGE)

                qualified = []
                for p in properties:
                    # Rule 1: Only consider status 'available' and SAME listing (rent/sale)
                    if p.get("status") != "available" or p.get("listing") != booked_listing:
                        continue

                    # Rule 2: Price must be within 20% above or below booked property's price
                    p_price = p.get("price_pkr")
                    if not isinstance(p_price, (int, float)) or not (min_price <= p_price <= max_price):
                        continue

                    qualified.append(p)

                # Rule 3: Sort by same area first, then same type, then smallest price difference
                def sort_key(p: Dict[str, Any]) -> tuple:
                    is_same_area = (p.get("area", "").strip().lower() == booked_area)
                    is_same_type = (p.get("type", "").strip().lower() == booked_type)
                    price_diff = abs(p.get("price_pkr", 0) - booked_price)
                    return (
                        0 if is_same_area else 1,   # Same area first
                        0 if is_same_type else 1,   # Same type second
                        price_diff                  # Smallest price difference third
                    )

                qualified.sort(key=sort_key)

                # Rule 4: Add 'area_match' field (true or false) to each similar property
                for p in qualified[:3]:
                    prop_copy = dict(p)
                    prop_copy["area_match"] = (p.get("area", "").strip().lower() == booked_area)
                    similar_available.append(prop_copy)

            # Rule 5: If nothing qualifies, similar_available remains an empty list []

        return {
            "status": "success",
            "count": len(matching_available),
            "properties": matching_available,
            "booked_matches": matching_booked if property_id is not None else [],
            "similar_available": similar_available,
            "message": (
                f"Found {len(matching_available)} available property/properties."
                if matching_available
                else "No available properties matched your exact criteria."
            ),
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Search failed due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Tool 2: book_viewing
# ==============================================================================

def _book_viewing_unguarded(
    customer_name: Optional[str] = None,
    property_id: Optional[str] = None,
    viewing_time: Optional[str] = None,
    dry_run: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Schedules an in-person property viewing appointment with an agent covering the property's area.
    If multiple agents cover the area, books with the first agent who has the requested slot free.
    Validates all inputs, reserves the slot in agent_slots.csv, logs a staff alert,
    and appends the viewing record to viewings.csv. Does NOT change properties.csv.
    """
    try:
        # Populate missing agent slots for today and next 14 days
        ensure_slots(14)

        # Check 1: Ensure customer_name is a real name (not empty, not a made-up placeholder)
        clean_name = str(customer_name).strip() if customer_name else ""
        if (
            len(clean_name) < 2
            or clean_name.lower() in PLACEHOLDER_NAMES
            or not any(ch.isalpha() for ch in clean_name)
        ):
            return {
                "status": "error",
                "message": "Customer name is missing or is only a placeholder. Ask the customer for their real full name.",
            }

        # Check 2: Ensure property_id is provided
        if not property_id or not str(property_id).strip():
            return {
                "status": "error",
                "message": "Property ID is missing. Please specify which property you would like to book a viewing for.",
            }

        # Check 3: Ensure viewing_time is provided and not empty
        if not viewing_time or not str(viewing_time).strip():
            return {
                "status": "error",
                "message": "Viewing time is missing. Please provide a preferred date and time for the viewing.",
            }

        # Check 3b: Fixed format, not in the past, inside office hours
        viewing_dt, time_error = validate_viewing_time(viewing_time)
        if time_error:
            return {"status": "error", "message": time_error}
        viewing_time_readable = format_viewing_time(viewing_dt)

        # Check 4: Verify property existence in properties.csv
        properties = load_properties()
        target_property = None
        for p in properties:
            if str(p["property_id"]).strip() == str(property_id).strip():
                target_property = p
                break

        if target_property is None:
            return {
                "status": "error",
                "message": f"Property ID '{property_id}' does not exist in our listings.",
            }

        # Check 5: Verify property availability status
        if target_property["status"] != "available":
            return {
                "status": "error",
                "message": f"Property ID '{property_id}' is already booked and not available for new viewings.",
            }

        # Step a: Find agents covering the property's area
        area = target_property["area"]
        covering_agents = agents_for_area(area)
        if not covering_agents:
            return {
                "status": "error",
                "message": f"No agent currently covers the area '{area}'.",
            }

        # Step b: Verify slot is on the hour
        date_str = viewing_dt.strftime("%Y-%m-%d")
        time_str = viewing_dt.strftime("%H:%M")

        if viewing_dt.minute != 0:
            return build_slot_error(
                requested_time=str(viewing_time),
                reason="viewings start on the hour",
                date_str=date_str,
                area=area,
            )

        # Step c: A slot is available if ANY agent covering the area has it free. Book with the first such agent.
        slots = load_slots()
        assigned_agent = None
        target_slot = None

        for ag_name in covering_agents:
            for s in slots:
                if (
                    s["agent_name"].strip().lower() == ag_name.lower()
                    and s["date"].strip() == date_str
                    and s["time"].strip() == time_str
                    and s["status"].strip().lower() == "free"
                ):
                    assigned_agent = ag_name
                    target_slot = s
                    break
            if target_slot is not None:
                break

        # If no covering agent has this slot free, return shared error (no agent names)
        if target_slot is None:
            return build_slot_error(
                requested_time=str(viewing_time),
                reason="that time is not available",
                date_str=date_str,
                area=area,
            )

        if dry_run:
            return {
                "status": "needs_confirmation",
                "property_id": str(target_property["property_id"]),
                "viewing_time": viewing_time_readable,
                "property_details": target_property,
                "message": (
                    f"Viewing slot on {viewing_time_readable} for Property ID "
                    f"{target_property['property_id']} is available. Ready for customer confirmation."
                ),
            }

        # Step d: Slot is free - reserve it and save
        target_slot["status"] = "booked"
        target_slot["customer_name"] = clean_name
        target_slot["property_id"] = str(target_property["property_id"])
        target_slot["listing"] = str(target_property["listing"])
        save_slots(slots)

        # Append to viewings.csv with agent_name, status 'booked', and unique booking_id
        booking_id = append_viewing(
            customer_name=clean_name,
            property_id=str(target_property["property_id"]),
            property_name=make_property_name(target_property),
            viewing_time=viewing_time_readable,
            agent_name=assigned_agent,
            status="booked",
        )

        # Notify staff silently via staff_alerts.log (never printed to chat)
        notify_staff(
            f"[New viewing] {clean_name} | Booking {booking_id} | Agent {assigned_agent} | "
            f"Property {target_property['property_id']} ({target_property['listing']}) | {viewing_time_readable}"
        )

        return {
            "status": "success",
            "booking_id": booking_id,
            "message": (
                f"Viewing confirmed for {clean_name} for Property ID "
                f"{target_property['property_id']} on {viewing_time_readable}. "
                f"Your Booking ID is {booking_id} — please keep it, as you will need it to cancel or reschedule."
            ),
            "agent_name": assigned_agent,
            "property_details": target_property,
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Booking failed due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Tool 3: find_free_slots
# ==============================================================================

def find_free_slots(
    property_id: str,
    date: str,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Returns combined free one-hour viewing slots for the property's area on the required date.
    Does NOT include any agent names.
    If no free slots are available on that date, returns status 'success' with an empty list.
    """
    try:
        ensure_slots(14)

        if not property_id or not str(property_id).strip():
            return {
                "status": "error",
                "message": "property_id is required to check viewing slot availability.",
            }

        if not date or not str(date).strip():
            return {
                "status": "error",
                "message": "date is required and must be in YYYY-MM-DD format (for example '2026-11-23').",
            }

        try:
            parsed_date = datetime.strptime(str(date).strip(), "%Y-%m-%d").date()
            date_clean = parsed_date.strftime("%Y-%m-%d")
        except ValueError:
            return {
                "status": "error",
                "message": "date must be in YYYY-MM-DD format (for example '2026-11-23').",
            }

        properties = load_properties()
        target_property = None
        for p in properties:
            if str(p["property_id"]).strip() == str(property_id).strip():
                target_property = p
                break

        if target_property is None:
            return {
                "status": "error",
                "message": f"Property ID '{property_id}' does not exist in our listings.",
            }

        area = target_property["area"]
        covering = agents_for_area(area)
        if not covering:
            return {
                "status": "error",
                "message": f"No agent currently covers the area '{area}'.",
            }

        combined_slots = combined_free_slots_for_area(area, date_clean)

        if not combined_slots:
            instruction = "Say politely that there are no slots on that day and ask which other day the customer prefers. Do not mention agents."
            return {
                "status": "success",
                "property_id": str(property_id).strip(),
                "date": date_clean,
                "slots": [],
                "free_slots": "",
                "instruction": instruction,
                "message": f"No viewing slots are available on {date_clean}. {instruction}",
            }

        numbered = "\n".join(f"{i+1}. {s}" for i, s in enumerate(combined_slots))
        return {
            "status": "success",
            "property_id": str(property_id).strip(),
            "date": date_clean,
            "slots": combined_slots,
            "free_slots": numbered,
            "message": f"Available viewing slots for {date_clean}:\n{numbered}",
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to find free slots due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Tool 4: cancel_viewing
# ==============================================================================

def _find_future_booking_slot(
    clean_name: str,
    clean_bid: str,
    slots: List[Dict[str, str]],
) -> Tuple[Optional[Dict[str, str]], Optional[Dict[str, str]]]:
    """
    Locate an active viewing row in viewings.csv by customer_name + booking_id (case-insensitive)
    and its matching future 'booked' slot in agent_slots.csv.
    """
    viewings = load_viewings()
    viewing_row = None
    for r in reversed(viewings):
        if (
            r.get("customer_name", "").strip().lower() == clean_name.lower()
            and str(r.get("booking_id", "")).strip().upper() == clean_bid
            and r.get("status", "").strip().lower() in ("booked", "rescheduled")
        ):
            viewing_row = r
            break

    if viewing_row is None:
        return None, None

    row_pid = str(viewing_row.get("property_id", "")).strip()
    row_time = str(viewing_row.get("viewing_time", "")).strip()
    row_agent = str(viewing_row.get("agent_name", "")).strip().lower()
    now = datetime.now()

    fallback_slot = None
    for s in slots:
        if (
            s["customer_name"].strip().lower() == clean_name.lower()
            and str(s["property_id"]).strip() == row_pid
            and s["status"].strip().lower() == "booked"
        ):
            try:
                slot_dt = datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            if slot_dt <= now:
                continue
            if fallback_slot is None:
                fallback_slot = s
            if (
                format_viewing_time(slot_dt) == row_time
                and (not row_agent or s["agent_name"].strip().lower() == row_agent)
            ):
                return viewing_row, s

    return (viewing_row, fallback_slot) if fallback_slot is not None else (None, None)


def cancel_viewing(
    customer_name: Optional[str] = None,
    booking_id: Optional[str] = None,
    dry_run: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Cancels an existing future booked viewing by customer_name and booking_id.
    Frees the slot in agent_slots.csv, updates viewings.csv status to cancelled,
    and notifies staff silently.
    """
    clean_name = str(customer_name).strip() if customer_name else ""
    clean_bid = str(booking_id).strip().upper() if booking_id else ""

    def _do_cancel() -> Dict[str, Any]:
        try:
            if not clean_name or not clean_bid:
                return {
                    "status": "error",
                    "message": "Both customer_name and booking_id are required to cancel a viewing.",
                }

            slots = load_slots()
            viewing_row, target_slot = _find_future_booking_slot(clean_name, clean_bid, slots)

            if target_slot is None or viewing_row is None:
                return {
                    "status": "error",
                    "message": NOT_FOUND_BOOKING_MSG,
                }

            clean_pid = str(viewing_row.get("property_id", "")).strip()
            agent_name = target_slot["agent_name"].strip()
            slot_dt = datetime.strptime(f"{target_slot['date'].strip()} {target_slot['time'].strip()}", "%Y-%m-%d %H:%M")
            readable_time = format_viewing_time(slot_dt)

            if dry_run:
                return {
                    "status": "needs_confirmation",
                    "booking_id": clean_bid,
                    "property_id": clean_pid,
                    "viewing_time": readable_time,
                    "message": (
                        f"Found Booking ID {clean_bid} for Property ID {clean_pid} on {readable_time}. "
                        "Ready for customer confirmation."
                    ),
                }

            # Free the slot in agent_slots.csv
            target_slot["status"] = "free"
            target_slot["customer_name"] = ""
            target_slot["property_id"] = ""
            target_slot["listing"] = ""
            save_slots(slots)

            # Set matching viewings.csv row to status cancelled
            update_viewings_status(clean_name, clean_bid, old_status="booked", new_status="cancelled")
            try:
                _prop_name = next(make_property_name(pp) for pp in load_properties() if str(pp["property_id"]).strip() == clean_pid)
            except Exception:
                _prop_name = str(viewing_row.get("property_name", "")).strip()
            log_viewing_event(
                "cancelled",
                clean_name,
                clean_pid,
                _prop_name,
                readable_time,
                agent_name,
                booking_id=clean_bid,
            )

            # Notify staff silently via staff_alerts.log
            notify_staff(
                f"[Cancelled] {clean_name} | Booking {clean_bid} | Agent {agent_name} | Property {clean_pid} | {readable_time}"
            )

            return {
                "status": "success",
                "booking_id": clean_bid,
                "message": f"Your viewing (Booking ID {clean_bid}) for Property ID {clean_pid} on {readable_time} has been successfully cancelled.",
            }

        except Exception as exc:
            return {
                "status": "error",
                "message": f"Cancellation failed due to unexpected error: {str(exc)}",
            }

    if clean_bid and not dry_run:
        return durable.run_once(f"cancel:{clean_bid}", _do_cancel, ttl_seconds=7 * 86400)
    return _do_cancel()


# ==============================================================================
# Tool 5: reschedule_viewing
# ==============================================================================

def reschedule_viewing(
    customer_name: Optional[str] = None,
    booking_id: Optional[str] = None,
    new_time: Optional[str] = None,
    different_agent: Optional[bool] = False,
    dry_run: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Reschedules an existing future booked viewing (matched by customer_name + booking_id)
    to a new time. Default uses the same agent; if different_agent is True, uses another covering agent.
    Never leaves the customer without a booking if target slot is not available.
    """
    clean_bid = str(booking_id).strip().upper() if booking_id else ""
    clean_new_time = " ".join(str(new_time or "").strip().split())

    def _do_reschedule() -> Dict[str, Any]:
        try:
            ensure_slots(14)

            clean_name = str(customer_name).strip() if customer_name else ""
            if not clean_name or not clean_bid:
                return {
                    "status": "error",
                    "message": "Both customer_name and booking_id are required to reschedule a viewing.",
                }

            if not clean_new_time:
                return {
                    "status": "error",
                    "message": "new_time is required to reschedule a viewing. Please provide preferred date and time.",
                }

            # Validate new_time format, office hours, and future time
            new_dt, time_error = validate_viewing_time(new_time)
            if time_error:
                return {"status": "error", "message": time_error}
            new_time_readable = format_viewing_time(new_dt)

            # Find customer's existing future booked viewing by name + booking_id
            slots = load_slots()
            viewing_row, old_slot = _find_future_booking_slot(clean_name, clean_bid, slots)
            if old_slot is None or viewing_row is None:
                return {
                    "status": "error",
                    "message": NOT_FOUND_BOOKING_MSG,
                }

            clean_pid = str(viewing_row.get("property_id", "")).strip()

            # Verify property exists
            properties = load_properties()
            target_property = None
            for p in properties:
                if str(p["property_id"]).strip() == clean_pid:
                    target_property = p
                    break

            if target_property is None:
                return {
                    "status": "error",
                    "message": f"Property ID '{clean_pid}' does not exist in our listings.",
                }

            area = target_property["area"]
            new_date_str = new_dt.strftime("%Y-%m-%d")
            new_time_str = new_dt.strftime("%H:%M")

            # Verify new slot is on the hour
            if new_dt.minute != 0:
                return build_slot_error(
                    requested_time=str(new_time),
                    reason="viewings start on the hour",
                    date_str=new_date_str,
                    area=area,
                )

            old_agent = old_slot["agent_name"].strip()
            covering_agents = agents_for_area(area)

            # Determine target agent: either a different agent or the same agent
            target_slot = None
            chosen_agent = None

            if different_agent:
                other_agents = [ag for ag in covering_agents if ag.lower() != old_agent.lower()]
                for ag in other_agents:
                    for s in slots:
                        if (
                            s["agent_name"].strip().lower() == ag.lower()
                            and s["date"].strip() == new_date_str
                            and s["time"].strip() == new_time_str
                            and s["status"].strip().lower() == "free"
                        ):
                            chosen_agent = ag
                            target_slot = s
                            break
                    if target_slot is not None:
                        break
            else:
                for s in slots:
                    if (
                        s["agent_name"].strip().lower() == old_agent.lower()
                        and s["date"].strip() == new_date_str
                        and s["time"].strip() == new_time_str
                        and s["status"].strip().lower() == "free"
                    ):
                        chosen_agent = old_agent
                        target_slot = s
                        break

            # If chosen slot is not free, leave existing booking unchanged and return error
            if target_slot is None:
                return build_slot_error(
                    requested_time=str(new_time),
                    reason="that time is not available",
                    date_str=new_date_str,
                    area=area,
                )

            if dry_run:
                return {
                    "status": "needs_confirmation",
                    "booking_id": clean_bid,
                    "property_id": clean_pid,
                    "viewing_time": new_time_readable,
                    "property_details": target_property,
                    "message": (
                        f"New slot {new_time_readable} is available for Booking ID {clean_bid} "
                        f"(Property ID {clean_pid}). Ready for customer confirmation."
                    ),
                }

            # Step 1: Book the new slot first
            target_slot["status"] = "booked"
            target_slot["customer_name"] = clean_name
            target_slot["property_id"] = clean_pid
            target_slot["listing"] = str(target_property["listing"])

            # Step 2: Free the old slot
            old_slot["status"] = "free"
            old_slot["customer_name"] = ""
            old_slot["property_id"] = ""
            old_slot["listing"] = ""

            # Step 3: Save updated slots
            save_slots(slots)

            # Step 4: Update viewings.csv IN PLACE (one booking = one row) and write the history line
            old_row_time = reschedule_viewings_row(clean_name, clean_bid, new_time_readable, chosen_agent)
            if old_row_time is None:
                append_viewing(
                    customer_name=clean_name,
                    property_id=clean_pid,
                    property_name=make_property_name(target_property),
                    viewing_time=new_time_readable,
                    agent_name=chosen_agent,
                    status="booked",
                    log_event=False,
                    booking_id=clean_bid,
                )
            _old_when = old_row_time or format_viewing_time(
                datetime.strptime(f"{old_slot['date'].strip()} {old_slot['time'].strip()}", "%Y-%m-%d %H:%M")
            )
            log_viewing_event(
                "rescheduled",
                clean_name,
                clean_pid,
                make_property_name(target_property),
                new_time_readable,
                chosen_agent,
                details=f"changed from {_old_when}",
                booking_id=clean_bid,
            )

            # Step 5: Notify staff silently
            old_dt = datetime.strptime(f"{old_slot['date'].strip()} {old_slot['time'].strip()}", "%Y-%m-%d %H:%M")
            old_time_readable = format_viewing_time(old_dt)
            notify_staff(
                f"[Rescheduled] {clean_name} | Booking {clean_bid} | Agent {chosen_agent} | "
                f"Property {clean_pid} | {old_time_readable} -> {new_time_readable}"
            )

            return {
                "status": "success",
                "booking_id": clean_bid,
                "message": (
                    f"Viewing (Booking ID {clean_bid}) for Property ID {clean_pid} has been rescheduled to {new_time_readable}. "
                    f"Our agent {chosen_agent} will contact you."
                ),
                "agent_name": chosen_agent,
                "property_details": target_property,
            }

        except Exception as exc:
            return {
                "status": "error",
                "message": f"Rescheduling failed due to unexpected error: {str(exc)}",
            }

    if clean_bid and clean_new_time and not dry_run:
        return durable.run_once(f"resched:{clean_bid}:{clean_new_time}", _do_reschedule, ttl_seconds=600)
    return _do_reschedule()


# ==============================================================================
# Guard: one customer, one viewing per property
# ==============================================================================

def find_existing_booking(customer_name, property_id):
    # Looks for a FUTURE slot already booked by this customer for this property.
    # If anything goes wrong here we return None, so a bug never blocks a normal booking.
    try:
        now = datetime.now()
        for row in load_slots():
            if str(row.get("status", "")).strip().lower() != "booked":
                continue
            if str(row.get("customer_name", "")).strip().lower() != str(customer_name).strip().lower():
                continue
            if str(row.get("property_id", "")).strip() != str(property_id).strip():
                continue
            slot_time = datetime.strptime(f"{row['date']} {row['time']}", "%Y-%m-%d %H:%M")
            if slot_time > now:
                return row
    except Exception:
        return None
    return None


def book_viewing(
    customer_name: Optional[str] = None,
    property_id: Optional[str] = None,
    viewing_time: Optional[str] = None,
    dry_run: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    norm_name = " ".join(str(customer_name or "").strip().lower().split())
    clean_pid = str(property_id or "").strip()
    clean_time = " ".join(str(viewing_time or "").strip().split())

    def _do_book() -> Dict[str, Any]:
        # Ensure existing viewings.csv rows have booking_id values even if duplicate guard triggers.
        load_viewings()
        # Guard: if this customer already has a viewing for this property, do not make a
        # second one. Gemini is told to ask if they want to change the old viewing instead.
        if customer_name and property_id:
            existing = find_existing_booking(customer_name, property_id)
            if existing:
                return {
                    "status": "error",
                    "message": (
                        f"This customer already has a viewing for Property {property_id} on "
                        f"{existing['date']} at {existing['time']}. Do not make a second booking. "
                        "Ask the customer if they want to change that viewing (then use "
                        "reschedule_viewing) or keep it."
                    ),
                }
        # No existing booking, so run the normal booking code (all the old checks still apply).
        return _book_viewing_unguarded(
            customer_name=customer_name,
            property_id=property_id,
            viewing_time=viewing_time,
            dry_run=dry_run,
            **kwargs,
        )

    if norm_name and clean_pid and clean_time and not dry_run:
        return durable.run_once(
            f"book:{norm_name}:{clean_pid}:{clean_time}",
            _do_book,
            ttl_seconds=600,
        )
    return _do_book()


# ==============================================================================
# Tool 6: find_my_bookings (sirf padhta hai, kuch badalta nahi)
# ==============================================================================

def find_my_bookings(
    customer_name: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Returns the customer's UPCOMING booked viewings (matched by exact name, case-insensitive).
    Read-only: never changes any CSV. Never returns agent names.
    """
    try:
        clean_name = str(customer_name).strip() if customer_name else ""
        if (
            len(clean_name) < 2
            or clean_name.lower() in PLACEHOLDER_NAMES
            or not any(ch.isalpha() for ch in clean_name)
        ):
            return {
                "status": "error",
                "message": "Customer name is missing or is only a placeholder. Ask the customer for their real full name.",
            }

        now = datetime.now()
        found = []
        for s in load_slots():
            if str(s.get("status", "")).strip().lower() != "booked":
                continue
            if str(s.get("customer_name", "")).strip().lower() != clean_name.lower():
                continue
            try:
                slot_dt = datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M")
            except (ValueError, KeyError):
                continue
            if slot_dt > now:
                found.append((slot_dt, s))
        found.sort(key=lambda x: x[0])

        if not found:
            return {
                "status": "success",
                "count": 0,
                "bookings": [],
                "message": (
                    f"No upcoming booked viewings were found under the name '{clean_name}'. "
                    "Say this politely and ask the customer for the exact name and Booking ID from their confirmation. Do not mention agents."
                ),
            }

        try:
            props = {str(p["property_id"]).strip(): p for p in load_properties()}
        except Exception:
            props = {}

        bookings = []
        lines = []
        for i, (dt, s) in enumerate(found, start=1):
            pid = str(s.get("property_id", "")).strip()
            prop = props.get(pid)
            prop_name = make_property_name(prop) if prop else ""
            when = format_viewing_time(dt)
            bookings.append({"property_id": pid, "property": prop_name, "viewing_time": when})
            lines.append(f"{i}. Property {pid}" + (f" ({prop_name})" if prop_name else "") + f" on {when}")

        numbered = "\n".join(lines)
        return {
            "status": "success",
            "count": len(bookings),
            "bookings": bookings,
            "message": (
                f"Upcoming booked viewings for {clean_name}:\n{numbered}\n"
                "Tell the customer these bookings (property, day, date and time with AM or PM) and "
                "remind them to use the Booking ID from their confirmation if they want to cancel or reschedule. "
                "Do not mention agents."
            ),
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Could not look up bookings due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Entry point: Run interactive chat via brain.py
# ==============================================================================
if __name__ == "__main__":
    from brain import run_chat

    run_chat()