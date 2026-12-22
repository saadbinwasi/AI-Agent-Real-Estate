"""
followups.py - Shared follow-up eligibility, queue storage, sanitization, and review logic.

Used by both followup_worker.py (drafting & sending) and admin.py (Follow-ups tab).
Does not import streamlit or call Gemini/Slack directly so offline tests and workers
stay clean.
"""

from __future__ import annotations

import csv
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import agent
import chat_log
import guards

# ==============================================================================
# Configuration Constants
# ==============================================================================

FOLLOWUP_AFTER_HOURS = 6
MAX_CHAT_AGE_HOURS = 48
APPROVAL_EXPIRES_HOURS = 24
QUIET_START = "01:00"
QUIET_END = "08:00"
TIMEZONE = "Asia/Karachi"
MAX_DRAFTS_PER_RUN = 20
MAX_FOLLOWUPS_PER_CHAT = 1

BASE_DIR = Path(__file__).resolve().parent
FOLLOWUPS_CSV = BASE_DIR / "followups.csv"
FOLLOWUP_LOG_CSV = BASE_DIR / "followup_log.csv"

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

FOLLOWUP_FIELDS = [
    "followup_id",
    "chat_id",
    "channel",
    "customer_name",
    "contact_ref",
    "areas",
    "created_at",
    "status",
    "draft",
    "final_text",
    "approved_by",
    "approved_at",
    "sent_at",
    "reason",
]

FOLLOWUP_LOG_FIELDS = ["time", "id", "status", "actor", "reason"]

VALID_STATUSES = {
    "pending_approval",
    "approved",
    "sending",
    "sent",
    "send_unknown",
    "approved_manual",
    "rejected",
    "expired",
    "cancelled",
    "failed",
}

MAX_SEND_RETRIES = 3

_queue_lock = threading.Lock()

_GUARD_REPLIES = {
    guards.REPLY_TOO_LONG,
    guards.REPLY_OFFICE_HANDLED,
    guards.REPLY_SCOPE_ONLY,
    guards.REPLY_RATE_LIMITED,
    guards.REPLY_DAILY_CAP,
    guards.REPLY_IDENTITY_MISMATCH,
    guards.REPLY_LOCKED_OUT,
    guards.REPLY_SAFE_FALLBACK,
}

_OPT_OUT_PATTERNS = [
    re.compile(r"\bnahi\s+chahiye\b", re.IGNORECASE),
    re.compile(r"\bnhi\s+chahiye\b", re.IGNORECASE),
    re.compile(r"\bband\s+k(?:a|e)?ro\b", re.IGNORECASE),
    re.compile(r"\bstop\b", re.IGNORECASE),
    re.compile(r"\bunsubscribe\b", re.IGNORECASE),
    re.compile(r"\bmat\s+bhej(?:o|en|na)\b", re.IGNORECASE),
    re.compile(r"\bnot\s+interested\b", re.IGNORECASE),
    re.compile(r"\bno\s+thanks?\b", re.IGNORECASE),
    re.compile(r"\bno\s+thank\s+you\b", re.IGNORECASE),
    re.compile(r"\bdo\s+not\s+(?:contact|message|text)\b", re.IGNORECASE),
    re.compile(r"\bdon'?t\s+(?:contact|message|text)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:no|nope|nahi|nhi)[.! ]*$", re.IGNORECASE),
]

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u26FF"
    "\u2700-\u27BF"
    "\uFE0F"
    "]+",
    flags=re.UNICODE,
)

_SLOT_TIME_RE = re.compile(r"\b\d{1,2}:00\s*(?:AM|PM)\b", re.IGNORECASE)


# ==============================================================================
# Time, Quiet Window, and Area Helpers
# ==============================================================================

def get_timezone() -> ZoneInfo:
    return ZoneInfo(TIMEZONE)


def now_karachi(now: Optional[datetime] = None) -> datetime:
    tz = get_timezone()
    if now is None:
        return datetime.now(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def parse_timestamp(ts: Any) -> Optional[datetime]:
    raw = str(ts or "").strip()
    if not raw:
        return None
    tz = get_timezone()
    for fmt in (TIME_FORMAT, "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=tz)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(raw)
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    except ValueError:
        return None


def format_timestamp(dt: Optional[datetime] = None) -> str:
    return now_karachi(dt).strftime(TIME_FORMAT)


def get_followup_after_hours() -> float:
    raw = os.getenv("FOLLOWUP_AFTER_HOURS", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return float(FOLLOWUP_AFTER_HOURS)


def _parse_hhmm(value: str) -> dt_time:
    hh, mm = value.strip().split(":", 1)
    return dt_time(int(hh), int(mm))


def in_quiet_window(now: Optional[datetime] = None) -> bool:
    if os.getenv("FOLLOWUP_QUIET", "").strip().lower() == "none":
        return False
    cur = now_karachi(now).time()
    start = _parse_hhmm(QUIET_START)
    end = _parse_hhmm(QUIET_END)
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def next_quiet_end(now: Optional[datetime] = None) -> datetime:
    cur_dt = now_karachi(now)
    end = _parse_hhmm(QUIET_END)
    candidate = cur_dt.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if cur_dt.time() >= end:
        candidate += timedelta(days=1)
    return candidate


def covers_area(areas_text: str, prop_area: str) -> bool:
    """Same matching rule as agent.agents_for_area() / admin.covers()."""
    target = str(prop_area or "").strip().lower()
    if not target:
        return False
    areas = [x.strip().lower() for x in str(areas_text or "").split(";") if x.strip()]
    return any(target == x or target in x or x in target for x in areas)


def parse_areas_field(areas_str: str) -> List[str]:
    return [a.strip() for a in re.split(r"[;,]", str(areas_str or "")) if a.strip()]


# ==============================================================================
# Text Sanitization
# ==============================================================================

def sanitize_followup_text(text: Any) -> str:
    """Strip emojis, unsafe markup/links/code/secrets, and redact PII."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    no_emoji = _EMOJI_RE.sub("", raw).strip()
    if not no_emoji:
        return ""

    safe_only, _changed = guards.safe_output(no_emoji)
    # If safe_output discarded everything and returned its canned fallback (when
    # the caller did not literally write that fallback), treat the draft as empty.
    if (
        safe_only == guards.REPLY_SAFE_FALLBACK
        and no_emoji.strip() != guards.REPLY_SAFE_FALLBACK
    ):
        return ""

    redacted = guards.redact(safe_only).strip()
    if not redacted or not any(ch.isalnum() for ch in redacted):
        return ""
    return redacted


# ==============================================================================
# Queue CSV & Audit Log (thread-safe, atomic writes)
# ==============================================================================

def _read_queue_unlocked() -> List[Dict[str, str]]:
    if not FOLLOWUPS_CSV.exists():
        return []
    try:
        with open(FOLLOWUPS_CSV, mode="r", newline="", encoding="utf-8") as f:
            rows = []
            for row in csv.DictReader(f):
                rows.append({field: str(row.get(field, "") or "") for field in FOLLOWUP_FIELDS})
            return rows
    except Exception:
        return []


def _write_queue_unlocked(rows: List[Dict[str, str]]) -> None:
    FOLLOWUPS_CSV.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(FOLLOWUPS_CSV.parent),
        prefix=".followups_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FOLLOWUP_FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow({field: str(row.get(field, "") or "") for field in FOLLOWUP_FIELDS})
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, FOLLOWUPS_CSV)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _append_log_unlocked(
    followup_id: str,
    status: str,
    actor: str,
    reason: str = "",
    now: Optional[datetime] = None,
) -> None:
    safe_reason = guards.redact(str(reason or ""))
    safe_reason = re.sub(r"[\r\n\t]+", " ", safe_reason).strip()[:120]
    FOLLOWUP_LOG_CSV.parent.mkdir(parents=True, exist_ok=True)
    is_new = (not FOLLOWUP_LOG_CSV.exists()) or FOLLOWUP_LOG_CSV.stat().st_size == 0
    with open(FOLLOWUP_LOG_CSV, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FOLLOWUP_LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(
            {
                "time": format_timestamp(now),
                "id": str(followup_id),
                "status": str(status),
                "actor": str(actor or "system"),
                "reason": safe_reason,
            }
        )


def load_followups() -> List[Dict[str, str]]:
    with _queue_lock:
        return _read_queue_unlocked()


def generate_followup_id(existing_ids: set[str]) -> str:
    while True:
        code = "".join(secrets.choice(_ID_ALPHABET) for _ in range(6))
        fid = f"FU-{code}"
        if fid not in existing_ids:
            return fid


def enqueue_draft(
    chat_id: str,
    channel: str,
    customer_name: str,
    contact_ref: str,
    areas: List[str],
    draft: str,
    now: Optional[datetime] = None,
    actor: str = "worker",
) -> Optional[Dict[str, str]]:
    """Atomically insert one pending_approval row if this chat is still under cap."""
    clean_draft = sanitize_followup_text(draft)
    if not clean_draft:
        return None
    areas_list = [a.strip() for a in areas if str(a).strip()]
    if not areas_list:
        return None

    with _queue_lock:
        rows = _read_queue_unlocked()
        if sum(1 for r in rows if r.get("chat_id") == chat_id) >= MAX_FOLLOWUPS_PER_CHAT:
            return None
        existing_ids = {r.get("followup_id", "") for r in rows}
        fid = generate_followup_id(existing_ids)
        row = {
            "followup_id": fid,
            "chat_id": str(chat_id),
            "channel": str(channel or "web"),
            "customer_name": str(customer_name or "").strip(),
            "contact_ref": "" if str(channel or "web") == "web" else str(contact_ref or ""),
            "areas": "; ".join(areas_list),
            "created_at": format_timestamp(now),
            "status": "pending_approval",
            "draft": clean_draft,
            "final_text": "",
            "approved_by": "",
            "approved_at": "",
            "sent_at": "",
            "reason": "",
        }
        rows.append(row)
        _write_queue_unlocked(rows)
        _append_log_unlocked(fid, "pending_approval", actor, "draft_created", now=now)
        return dict(row)


def load_visible_followups(
    areas_text: str,
    rows: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """Return follow-up rows whose areas overlap areas_text (chats with no area never shown)."""
    all_rows = load_followups() if rows is None else rows
    visible: List[Dict[str, str]] = []
    for row in all_rows:
        item_areas = parse_areas_field(row.get("areas", ""))
        if item_areas and any(covers_area(areas_text, a) for a in item_areas):
            visible.append(row)
    return visible


def approve_followup(
    followup_id: str,
    edited_text: str,
    agent_name: str,
    areas_text: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """Sanitize edited_text and mark a pending_approval item approved."""
    clean_final = sanitize_followup_text(edited_text)
    if not clean_final:
        return False, "Follow-up message became empty after safety filtering."

    with _queue_lock:
        rows = _read_queue_unlocked()
        target = next((r for r in rows if r.get("followup_id") == followup_id), None)
        if target is None:
            return False, "Follow-up item not found."
        if areas_text is not None:
            item_areas = parse_areas_field(target.get("areas", ""))
            if not item_areas or not any(covers_area(areas_text, a) for a in item_areas):
                return False, "You do not have access to this area."
        if target.get("status") != "pending_approval":
            return False, f"Cannot approve item in status '{target.get('status')}'."

        approved_at = format_timestamp(now)
        target["final_text"] = clean_final
        target["approved_by"] = str(agent_name or "").strip()
        target["approved_at"] = approved_at
        target["status"] = "approved"
        target["reason"] = ""
        _write_queue_unlocked(rows)
        _append_log_unlocked(followup_id, "approved", target["approved_by"], "approved_by_agent", now=now)
        return True, "Follow-up approved."


def reject_followup(
    followup_id: str,
    agent_name: str,
    areas_text: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """Mark a pending_approval item rejected."""
    with _queue_lock:
        rows = _read_queue_unlocked()
        target = next((r for r in rows if r.get("followup_id") == followup_id), None)
        if target is None:
            return False, "Follow-up item not found."
        if areas_text is not None:
            item_areas = parse_areas_field(target.get("areas", ""))
            if not item_areas or not any(covers_area(areas_text, a) for a in item_areas):
                return False, "You do not have access to this area."
        if target.get("status") != "pending_approval":
            return False, f"Cannot reject item in status '{target.get('status')}'."

        target["status"] = "rejected"
        target["approved_by"] = str(agent_name or "").strip()
        target["reason"] = "rejected_by_agent"
        _write_queue_unlocked(rows)
        _append_log_unlocked(followup_id, "rejected", target["approved_by"], "rejected_by_agent", now=now)
        return True, "Follow-up rejected."


def transition_approved_item(
    followup_id: str,
    new_status: str,
    actor: str = "worker",
    reason: str = "",
    sent_at: Optional[str] = None,
    now: Optional[datetime] = None,
    expected_statuses: tuple[str, ...] = ("approved",),
) -> bool:
    """Atomically transition an item in expected_statuses (idempotent guard against double-send)."""
    if new_status not in VALID_STATUSES:
        return False
    with _queue_lock:
        rows = _read_queue_unlocked()
        target = next((r for r in rows if r.get("followup_id") == followup_id), None)
        if target is None or target.get("status") not in expected_statuses:
            return False
        target["status"] = new_status
        target["reason"] = str(reason or "")
        if sent_at is not None:
            target["sent_at"] = sent_at
        _write_queue_unlocked(rows)
        _append_log_unlocked(followup_id, new_status, actor, reason, now=now)
        return True


# ==============================================================================
# Chat & Property State Inspection (read-only on real CSVs)
# ==============================================================================

def _load_properties_by_id() -> Dict[str, Dict[str, Any]]:
    try:
        return {
            str(p.get("property_id", "")).strip(): p
            for p in agent.load_properties()
            if str(p.get("property_id", "")).strip()
        }
    except Exception:
        return {}


def _load_agent_areas_list() -> List[str]:
    try:
        return [str(a.get("areas", "")) for a in agent.load_agents() if str(a.get("areas", "")).strip()]
    except Exception:
        return []


def extract_shown_property_ids(
    chat: Dict[str, Any],
    prop_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[str]:
    """Collect property IDs shown or discussed in a saved chat."""
    if prop_by_id is None:
        prop_by_id = _load_properties_by_id()
    seen: set[str] = set()
    ordered: List[str] = []

    def add_pid(val: str) -> None:
        clean = str(val or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            ordered.append(clean)

    for pid in chat.get("properties") or []:
        add_pid(pid)

    for m in chat.get("messages") or []:
        for t in m.get("tools") or []:
            args = t.get("args") or {}
            if args.get("property_id"):
                add_pid(args.get("property_id"))
            summary = str(t.get("summary", ""))
            for group in re.findall(r"(?:available|similar)=\[([^\]]*)\]", summary):
                for num in re.findall(r"\d+", group):
                    add_pid(num)
        content = str(m.get("content", ""))
        for match in re.findall(r"\bproperty\s*#?\s*(\d+)\b", content, re.IGNORECASE):
            if not prop_by_id or match in prop_by_id:
                add_pid(match)

    return ordered


def _chat_has_booking(chat: Dict[str, Any]) -> bool:
    for act in chat.get("actions") or []:
        if act.get("kind") in ("booked", "rescheduled") and act.get("ok") == "yes":
            return True
    for m in chat.get("messages") or []:
        for t in m.get("tools") or []:
            name = str(t.get("name", "")).removeprefix("desk_")
            if name in ("book_viewing", "reschedule_viewing") and t.get("status") == "success":
                return True
    return False


def customer_has_future_booking(customer_name: str, now: Optional[datetime] = None) -> bool:
    """Check agent_slots.csv and viewings.csv (read-only) for future booked viewings."""
    clean_name = str(customer_name or "").strip().lower()
    if not clean_name:
        return False
    cur_naive = now_karachi(now).replace(tzinfo=None)

    try:
        for row in agent.load_slots():
            if str(row.get("status", "")).strip().lower() != "booked":
                continue
            if str(row.get("customer_name", "")).strip().lower() != clean_name:
                continue
            try:
                slot_dt = datetime.strptime(
                    f"{row['date'].strip()} {row['time'].strip()}", "%Y-%m-%d %H:%M"
                )
                if slot_dt > cur_naive:
                    return True
            except Exception:
                continue
    except Exception:
        pass

    # Also inspect viewings.csv purely read-only (avoiding agent.load_viewings() write side effects)
    try:
        if agent.VIEWINGS_CSV.exists():
            with open(agent.VIEWINGS_CSV, mode="r", newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    if str(row.get("status", "")).strip().lower() not in ("booked", "rescheduled"):
                        continue
                    if str(row.get("customer_name", "")).strip().lower() != clean_name:
                        continue
                    vt = str(row.get("viewing_time", "")).strip()
                    try:
                        vdt = datetime.strptime(vt, "%a %d %b %Y - %I:%M %p")
                        if vdt > cur_naive:
                            return True
                    except Exception:
                        continue
    except Exception:
        pass
    return False


def is_opt_out_text(text: Any) -> bool:
    norm = guards.normalize(text).lower()
    if not norm:
        return False
    return any(pat.search(norm) for pat in _OPT_OUT_PATTERNS)


def chat_has_opt_out(chat: Dict[str, Any]) -> bool:
    if bool(chat.get("opted_out")):
        return True
    for m in chat.get("messages") or []:
        if m.get("role") != "user":
            continue
        if is_opt_out_text(m.get("content", "")):
            return True
    return False


def contact_has_opted_out(contact_ref: str) -> bool:
    """Return True if any saved chat, queue entry, or do-not-contact hash opted out."""
    clean_ref = str(contact_ref or "").strip()
    if not clean_ref:
        return False
    try:
        import customer_memory
        if customer_memory.is_do_not_contact(clean_ref):
            return True
    except Exception:
        pass
    try:
        for ch in chat_log.load_chats():
            if str(ch.get("contact_ref", "")).strip() == clean_ref and chat_has_opt_out(ch):
                return True
    except Exception:
        pass
    for r in load_followups():
        if str(r.get("contact_ref", "")).strip() == clean_ref and r.get("reason") == "customer_opted_out":
            return True
    return False


def forget_contact_followups(
    contact_ref: str,
    uid_hash: str,
    now: Optional[datetime] = None,
) -> int:
    """Erase pending follow-up text for a forgotten customer and log one text-free line."""
    clean_ref = str(contact_ref or "").strip()
    short_id = f"DNC-{str(uid_hash)[:8].upper()}"
    wiped = 0
    with _queue_lock:
        rows = _read_queue_unlocked()
        changed = False
        for row in rows:
            if str(row.get("contact_ref", "")).strip() != clean_ref:
                continue
            if row.get("status") in ("pending_approval", "approved", "approved_manual", "sending"):
                row["status"] = "cancelled"
                row["reason"] = "forgotten_by_customer"
            row["draft"] = ""
            row["final_text"] = ""
            row["customer_name"] = ""
            wiped += 1
            changed = True
        if changed:
            _write_queue_unlocked(rows)
        _append_log_unlocked(short_id, "forgotten", "customer", "forget_me", now=now)
    return wiped


def mark_slack_opt_out(contact_ref: str, now: Optional[datetime] = None) -> int:
    """Cancel any pending/approved follow-ups for an opted-out Slack user."""
    clean_ref = str(contact_ref or "").strip()
    if not clean_ref:
        return 0
    cancelled = 0
    with _queue_lock:
        rows = _read_queue_unlocked()
        changed = False
        for row in rows:
            if str(row.get("contact_ref", "")).strip() != clean_ref:
                continue
            if row.get("status") in ("pending_approval", "approved"):
                row["status"] = "cancelled"
                row["reason"] = "customer_opted_out"
                _append_log_unlocked(
                    row["followup_id"],
                    "cancelled",
                    "customer",
                    "customer_opted_out",
                    now=now,
                )
                cancelled += 1
                changed = True
        if changed:
            _write_queue_unlocked(rows)
    return cancelled


def record_send_failure(
    followup_id: str,
    err_reason: str,
    max_tries: int = MAX_SEND_RETRIES,
    now: Optional[datetime] = None,
) -> Tuple[str, int]:
    """Record a Slack delivery failure; keep 'approved' up to max_tries, then mark 'failed'."""
    safe_err = re.sub(r"[\r\n\t]+", " ", guards.redact(str(err_reason or "slack_error"))).strip()[:80]
    with _queue_lock:
        rows = _read_queue_unlocked()
        target = next((r for r in rows if r.get("followup_id") == followup_id), None)
        if target is None or target.get("status") not in ("approved", "sending"):
            return (target.get("status", "") if target else ""), 0
        target["status"] = "approved"

        prior_retries = 0
        if FOLLOWUP_LOG_CSV.exists():
            try:
                with open(FOLLOWUP_LOG_CSV, mode="r", newline="", encoding="utf-8") as f:
                    for entry in csv.DictReader(f):
                        if entry.get("id") == followup_id and entry.get("status") == "send_retry":
                            prior_retries += 1
            except Exception:
                pass

        attempts = prior_retries + 1
        _append_log_unlocked(
            followup_id,
            "send_retry",
            "worker",
            f"attempt_{attempts}:{safe_err}",
            now=now,
        )

        if attempts >= max_tries:
            fail_reason = f"slack_failed_after_{attempts}_tries:{safe_err}"[:120]
            target["status"] = "failed"
            target["reason"] = fail_reason
            _write_queue_unlocked(rows)
            _append_log_unlocked(followup_id, "failed", "worker", fail_reason, now=now)
            return "failed", attempts

        target["reason"] = f"retry_{attempts}_of_{max_tries}:{safe_err}"[:120]
        _write_queue_unlocked(rows)
        return "approved", attempts


def chat_has_guard_or_ai_error(chat: Dict[str, Any]) -> bool:
    if bool(chat.get("had_error")):
        return True
    for m in chat.get("messages") or []:
        if bool(m.get("error")):
            return True
        content = str(m.get("content", "")).strip()
        if m.get("role") == "assistant" and content in _GUARD_REPLIES:
            return True
        if m.get("role") == "user":
            ok, _reply, _guard = guards.check_input(None, content)
            if not ok:
                return True
        for t in m.get("tools") or []:
            if str(t.get("status", "")).lower() == "blocked":
                return True
            summary = str(t.get("summary", ""))
            if any(r in summary for r in _GUARD_REPLIES):
                return True
    return False


def _assistant_showed_options_or_asked(msg: Dict[str, Any]) -> bool:
    if msg.get("role") != "assistant":
        return False
    for t in msg.get("tools") or []:
        name = str(t.get("name", "")).removeprefix("desk_")
        if name in ("search_properties", "find_free_slots") and str(t.get("status", "")).lower() == "success":
            return True
    content = str(msg.get("content", "")).strip()
    if not content:
        return False
    if "?" in content:
        return True
    if re.search(r"\bproperty\s*#?\s*\d+\b", content, re.IGNORECASE):
        return True
    if _SLOT_TIME_RE.search(content):
        return True
    return False


def _customer_replied_after_draft(chat: Dict[str, Any], draft_created_at: str) -> bool:
    created_dt = parse_timestamp(draft_created_at)
    if created_dt is None:
        return False
    for m in chat.get("messages") or []:
        if m.get("role") != "user":
            continue
        msg_dt = parse_timestamp(m.get("time"))
        if msg_dt is not None and msg_dt > created_dt:
            return True
    return False


def evaluate_chat_eligibility(
    chat: Dict[str, Any],
    now: Optional[datetime] = None,
    existing_queue: Optional[List[Dict[str, str]]] = None,
    prop_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    agent_areas_list: Optional[List[str]] = None,
) -> Tuple[bool, str, List[str], List[str]]:
    """
    Evaluate rules (a)-(g) for creating a follow-up draft.
    Returns (eligible, reason, areas, shown_property_ids).
    """
    cur_now = now_karachi(now)
    messages = chat.get("messages") or []
    if not messages:
        return False, "empty_chat", [], []

    # (e) No guard block and no AI error
    if chat_has_guard_or_ai_error(chat):
        return False, "guard_or_ai_error", [], []

    # (a) Last message from assistant showing properties/slots or asking a question
    last_msg = messages[-1]
    if not _assistant_showed_options_or_asked(last_msg):
        return False, "last_message_not_prompt", [], []

    last_dt = parse_timestamp(chat.get("last_activity") or last_msg.get("time"))
    if last_dt is None:
        return False, "missing_timestamp", [], []
    silence = cur_now - last_dt
    after_hours = get_followup_after_hours()
    if silence < timedelta(hours=after_hours):
        return False, "too_recent", [], []

    started_dt = parse_timestamp(chat.get("started_at")) or last_dt
    if (cur_now - started_dt) > timedelta(hours=MAX_CHAT_AGE_HOURS):
        return False, "chat_too_old", [], []

    # (b) Area known and covered by at least one agent (chats with no area are skipped)
    if prop_by_id is None:
        prop_by_id = _load_properties_by_id()
    prop_area_map = {pid: str(p.get("area", "")).strip() for pid, p in prop_by_id.items()}
    areas = chat_log.chat_areas(chat, prop_area_map)
    if not areas:
        return False, "no_area", [], []

    if agent_areas_list is None:
        agent_areas_list = _load_agent_areas_list()
    if not any(covers_area(ag_areas, chat_area) for ag_areas in agent_areas_list for chat_area in areas):
        return False, "area_not_covered", areas, []

    # (c) No booking made in chat and no future booking under customer_name
    if _chat_has_booking(chat):
        return False, "already_booked_in_chat", areas, []
    customer_name = str(chat.get("customer_name", "")).strip()
    if customer_name and customer_has_future_booking(customer_name, now=cur_now):
        return False, "customer_has_future_booking", areas, []

    # (d) Customer did not opt out (in this chat or across this contact_ref)
    if chat_has_opt_out(chat) or contact_has_opted_out(str(chat.get("contact_ref", ""))):
        return False, "customer_opted_out", areas, []

    # (f) No earlier follow-up for this chat
    queue = load_followups() if existing_queue is None else existing_queue
    cid = str(chat.get("chat_id", "")).strip()
    if sum(1 for r in queue if r.get("chat_id") == cid) >= MAX_FOLLOWUPS_PER_CHAT:
        return False, "already_followed_up", areas, []

    # (g) At least one property shown is still available in properties.csv
    shown_pids = extract_shown_property_ids(chat, prop_by_id)
    if not shown_pids:
        return False, "no_property_shown", areas, []
    has_available = any(
        str(prop_by_id.get(pid, {}).get("status", "")).strip().lower() == "available"
        for pid in shown_pids
    )
    if not has_available:
        return False, "no_available_property", areas, shown_pids

    return True, "eligible", areas, shown_pids


def recheck_before_send(
    row: Dict[str, str],
    chat: Optional[Dict[str, Any]],
    now: Optional[datetime] = None,
    prop_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[bool, str]:
    """Re-verify customer silence, no booking, no opt-out, and property availability before sending."""
    if prop_by_id is None:
        prop_by_id = _load_properties_by_id()

    if chat is not None:
        if _customer_replied_after_draft(chat, row.get("created_at", "")):
            return False, "customer_replied"
        if _chat_has_booking(chat):
            return False, "customer_booked"
        if chat_has_opt_out(chat):
            return False, "customer_opted_out"
        shown_pids = extract_shown_property_ids(chat, prop_by_id)
        if not shown_pids or not any(
            str(prop_by_id.get(pid, {}).get("status", "")).strip().lower() == "available"
            for pid in shown_pids
        ):
            return False, "property_unavailable"

    contact_ref = str(row.get("contact_ref") or (chat.get("contact_ref") if chat else "") or "").strip()
    if contact_ref and contact_has_opted_out(contact_ref):
        return False, "customer_opted_out"

    cname = str(row.get("customer_name") or (chat.get("customer_name") if chat else "") or "").strip()
    if cname and customer_has_future_booking(cname, now=now):
        return False, "customer_booked"

    return True, "ok"


def get_chat_by_id(chat_id: str) -> Optional[Dict[str, Any]]:
    try:
        path = chat_log.CHAT_DIR / f"{chat_id}.json"
        if path.exists():
            import json
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None
