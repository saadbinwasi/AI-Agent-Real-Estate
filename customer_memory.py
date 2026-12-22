"""
customer_memory.py - Allowlisted structured Slack customer profiles & Forget-Me privacy controls.

Stores at most one short, structured profile per Slack user_id under DURABLE_STATE_DIR
(via durable.py). Profiles are built strictly from structured tool arguments/results
(never free text), reject PII/long strings via guards.redact, expire after 90 days,
and support full 'Forget me' erasure while preserving active viewing rows for agents.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import chat_log
import durable
import followups
import guards

PROFILE_BUCKET = "customer_profiles"
DNC_BUCKET = "do_not_contact"
PROFILE_TTL_DAYS = 90
PROFILE_TTL_SECONDS = PROFILE_TTL_DAYS * 86400
MAX_AREAS = 3
MAX_PAST_VIEWINGS = 5
MAX_SHORT_STR_CHARS = 48

ALLOWED_FIELDS = {
    "name",
    "preferred_language",
    "listing",
    "areas",
    "bedrooms",
    "budget_pkr",
    "past_viewings",
    "updated_at",
}

FORGET_REPLY = (
    "I have deleted your profile, conversation history, saved chats, pending follow-up drafts, "
    "and account links, and marked your account as do-not-contact. "
    "Your upcoming viewing stays on our agent's list until it takes place; ask to cancel it first if you do not want it."
)

_FORGET_PATTERNS = [
    re.compile(r"\bforget\s+me\b", re.IGNORECASE),
    re.compile(r"\bforget\s+my\s+(?:details|data|info|information|profile)\b", re.IGNORECASE),
    re.compile(r"\bdelete\s+my\s+(?:data|details|info|information|profile|history|chats?)\b", re.IGNORECASE),
    re.compile(r"\bmeri\s+(?:details|data|information)\s+(?:delete|mita|hata)\s*(?:karo|kro|do)\b", re.IGNORECASE),
    re.compile(r"\bmera\s+data\s+(?:mita|delete|hata)\s*(?:do|karo|kro)\b", re.IGNORECASE),
    re.compile(r"\bmujhe\s+(?:bhool|bhul)\s+jao\b", re.IGNORECASE),
]

_ROMAN_URDU_HINT_RE = re.compile(
    r"\b(?:mein|par|dikhao|dekho|chahiye|karo|kro|kardo|karna|karein|wahi|pehle|kal|baje|kiraya|kharidna|kya|hai|hain|naam|meri|mera|mujhe|aap|batao|bata)\b",
    re.IGNORECASE,
)

_URL_RE = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)


def hash_user_id(user_id: str) -> str:
    """One-way SHA-256 digest of a Slack user_id for do-not-contact tracking."""
    return hashlib.sha256(f"pt-dnc:{str(user_id).strip()}".encode("utf-8")).hexdigest()


def is_forget_request(text: Any) -> bool:
    norm = guards.normalize(text)
    if not norm:
        return False
    return any(pat.search(norm) for pat in _FORGET_PATTERNS)


def detect_language_tag(text: Any) -> str:
    """Return strict 2-value enum ('roman_urdu' or 'english') without storing free text."""
    norm = guards.normalize(text)
    if norm and _ROMAN_URDU_HINT_RE.search(norm):
        return "roman_urdu"
    return "english"


def is_do_not_contact(user_id: Optional[str]) -> bool:
    clean = str(user_id or "").strip()
    if not clean:
        return False
    return durable.load_state(DNC_BUCKET, hash_user_id(clean)) is not None


def _is_clean_short_value(val: Any, max_len: int = MAX_SHORT_STR_CHARS, allow_digits: bool = True) -> Optional[str]:
    """Validate short structured strings; reject PII (phone/CNIC/card/email), URLs, code, or long text."""
    if not isinstance(val, str):
        return None
    s = re.sub(r"\s+", " ", val).strip()
    if not s or len(s) > max_len:
        return None
    if "\n" in val or "\r" in val:
        return None
    if _URL_RE.search(s):
        return None
    # Reject anything guards.redact transforms (phone, CNIC, card, email)
    if guards.redact(s) != s:
        return None
    # Reject HTML/code/secrets/filenames caught by guards.safe_output
    safe, changed = guards.safe_output(s)
    if changed or safe != s:
        return None
    if not allow_digits and any(ch.isdigit() for ch in s):
        return None
    return s


def sanitize_profile_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Filter raw dict down to ALLOWED_FIELDS only, validating every value."""
    clean: Dict[str, Any] = {}

    if "name" in raw:
        name = _is_clean_short_value(raw.get("name"), max_len=40, allow_digits=False)
        if name and len(name.split()) <= 4 and name.lower() not in chat_log.PLACEHOLDER_NAMES:
            clean["name"] = name

    if "preferred_language" in raw:
        lang = str(raw.get("preferred_language") or "").strip().lower()
        if lang in ("roman_urdu", "english"):
            clean["preferred_language"] = lang

    if "listing" in raw:
        listing = str(raw.get("listing") or "").strip().lower()
        if listing in ("rent", "sale"):
            clean["listing"] = listing

    if "areas" in raw and isinstance(raw.get("areas"), list):
        kept_areas: List[str] = []
        seen_lower: set[str] = set()
        for a in raw["areas"]:
            ca = _is_clean_short_value(a, max_len=40, allow_digits=True)
            if ca and ca.lower() not in seen_lower:
                seen_lower.add(ca.lower())
                kept_areas.append(ca)
        if kept_areas:
            clean["areas"] = kept_areas[-MAX_AREAS:]

    if "bedrooms" in raw and raw.get("bedrooms") is not None and not isinstance(raw.get("bedrooms"), bool):
        try:
            beds = int(raw["bedrooms"])
            if 1 <= beds <= 20:
                clean["bedrooms"] = beds
        except (TypeError, ValueError):
            pass

    if "budget_pkr" in raw and raw.get("budget_pkr") is not None and not isinstance(raw.get("budget_pkr"), bool):
        try:
            budget = int(raw["budget_pkr"])
            if 1000 <= budget <= 5_000_000_000:
                clean["budget_pkr"] = budget
        except (TypeError, ValueError):
            pass

    if "past_viewings" in raw and isinstance(raw.get("past_viewings"), list):
        kept_v: List[Dict[str, str]] = []
        for item in raw["past_viewings"]:
            if not isinstance(item, dict):
                continue
            pid = _is_clean_short_value(str(item.get("property_id", "")), max_len=12, allow_digits=True)
            dt_val = _is_clean_short_value(str(item.get("date", "")), max_len=32, allow_digits=True)
            if pid and dt_val:
                kept_v.append({"property_id": pid, "date": dt_val})
        if kept_v:
            clean["past_viewings"] = kept_v[-MAX_PAST_VIEWINGS:]

    if "updated_at" in raw:
        try:
            clean["updated_at"] = float(raw["updated_at"])
        except (TypeError, ValueError):
            clean["updated_at"] = time.time()
    else:
        clean["updated_at"] = time.time()

    return {k: v for k, v in clean.items() if k in ALLOWED_FIELDS}


def _prune_expired_profiles() -> Dict[str, Dict[str, Any]]:
    all_profiles = durable.load_state(PROFILE_BUCKET) or {}
    cutoff = time.time() - PROFILE_TTL_SECONDS
    fresh: Dict[str, Dict[str, Any]] = {}
    changed = False
    for uid, prof in all_profiles.items():
        if not isinstance(prof, dict):
            changed = True
            continue
        try:
            updated = float(prof.get("updated_at", 0))
        except (TypeError, ValueError):
            updated = 0.0
        if updated < cutoff:
            durable.clear_state(PROFILE_BUCKET, uid)
            changed = True
            continue
        fresh[uid] = prof
    return fresh


def load_profile(user_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return validated, unexpired profile for Slack user_id, or None."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid or is_do_not_contact(clean_uid):
        return None
    fresh = _prune_expired_profiles()
    prof = fresh.get(clean_uid)
    return dict(prof) if isinstance(prof, dict) else None


def save_profile_fields(user_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Merge allowlisted & validated fields into user_id's profile in state/."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid or is_do_not_contact(clean_uid):
        return None

    existing = load_profile(clean_uid) or {}
    # Reject invalid scalar updates per-field instead of overwriting good data with bad
    merged = dict(existing)

    candidate = sanitize_profile_fields(fields)
    for k, v in candidate.items():
        if k == "areas":
            prev_areas = list(merged.get("areas") or [])
            seen = {a.lower() for a in prev_areas}
            for area in v:
                if area.lower() in seen:
                    prev_areas = [a for a in prev_areas if a.lower() != area.lower()]
                prev_areas.append(area)
                seen.add(area.lower())
            merged["areas"] = prev_areas[-MAX_AREAS:]
        elif k == "past_viewings":
            prev_v = list(merged.get("past_viewings") or [])
            for item in v:
                prev_v = [pv for pv in prev_v if not (pv.get("property_id") == item["property_id"] and pv.get("date") == item["date"])]
                prev_v.append(item)
            merged["past_viewings"] = prev_v[-MAX_PAST_VIEWINGS:]
        elif k != "updated_at":
            merged[k] = v

    merged["updated_at"] = float(fields.get("updated_at", time.time()))
    final = sanitize_profile_fields(merged)
    durable.save_state(PROFILE_BUCKET, clean_uid, final)
    return final


def update_profile_from_tool(
    user_id: Optional[str],
    tool_name: str,
    args: Optional[Dict[str, Any]],
    result: Any,
    preferred_language: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Update profile strictly from structured tool arguments/results (no free text)."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid or is_do_not_contact(clean_uid):
        return None
    if not isinstance(result, dict):
        return None

    clean_tool = str(tool_name or "").strip().removeprefix("desk_")
    fn_args = dict(args or {})
    updates: Dict[str, Any] = {}

    if preferred_language in ("roman_urdu", "english"):
        updates["preferred_language"] = preferred_language

    if clean_tool == "search_properties" and result.get("status") == "success":
        if fn_args.get("area"):
            updates["areas"] = [str(fn_args["area"])]
        if fn_args.get("listing"):
            updates["listing"] = str(fn_args["listing"])
        if fn_args.get("bedrooms") is not None:
            updates["bedrooms"] = fn_args["bedrooms"]
        if fn_args.get("max_budget") is not None:
            updates["budget_pkr"] = fn_args["max_budget"]
        # If exact property_id matched in result, pick structured facts from matching property
        props = result.get("properties") or []
        if len(props) == 1 and isinstance(props[0], dict):
            p0 = props[0]
            if not updates.get("areas") and p0.get("area"):
                updates["areas"] = [str(p0["area"])]
            if not updates.get("listing") and p0.get("listing"):
                updates["listing"] = str(p0["listing"])
            if "bedrooms" not in updates and p0.get("bedrooms") is not None:
                updates["bedrooms"] = p0["bedrooms"]

    elif clean_tool == "book_viewing" and result.get("status") == "success":
        if fn_args.get("customer_name"):
            updates["name"] = str(fn_args["customer_name"])
        pid = str(fn_args.get("property_id") or "").strip()
        raw_time = str(fn_args.get("viewing_time") or "").strip()
        date_part = raw_time.split()[0] if raw_time else ""
        if pid and date_part:
            updates["past_viewings"] = [{"property_id": pid, "date": date_part}]
        prop_details = result.get("property_details")
        if isinstance(prop_details, dict):
            if prop_details.get("area"):
                updates["areas"] = [str(prop_details["area"])]
            if prop_details.get("listing"):
                updates["listing"] = str(prop_details["listing"])
            if prop_details.get("bedrooms") is not None:
                updates["bedrooms"] = prop_details["bedrooms"]

    if not updates:
        return None
    return save_profile_fields(clean_uid, updates)


def format_profile_hint(profile: Optional[Dict[str, Any]]) -> str:
    """Format the single ephemeral hint line for Gemini (never logged or saved)."""
    if not isinstance(profile, dict) or not profile:
        return ""
    bits: List[str] = []
    if profile.get("name"):
        bits.append(f"name={profile['name']}")
    if profile.get("preferred_language"):
        bits.append(f"language={profile['preferred_language']}")
    if profile.get("listing"):
        bits.append(f"listing={profile['listing']}")
    if profile.get("areas"):
        bits.append(f"areas={', '.join(profile['areas'])}")
    if profile.get("bedrooms") is not None:
        bits.append(f"bedrooms={profile['bedrooms']}")
    if profile.get("budget_pkr") is not None:
        bits.append(f"budget_pkr={profile['budget_pkr']}")
    if profile.get("past_viewings"):
        pv_str = "; ".join(f"Property {v['property_id']} on {v['date']}" for v in profile["past_viewings"])
        bits.append(f"past_viewings=[{pv_str}]")
    if not bits:
        return ""
    return (
        "Known from earlier (use only to save the customer's time; ask to confirm; never mention it to anyone else): "
        + " | ".join(bits)
    )


def forget_customer(user_id: Optional[str]) -> Dict[str, Any]:
    """
    Erase all customer data for Slack user_id across profiles, Slack state, chat_logs,
    follow-up drafts, and linked_customers.json while leaving active viewing rows intact.
    Marks sha256(user_id) as do-not-contact and writes one audit row to followup_log.csv.
    """
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        return {"ok": False}

    # 1. Delete customer profile
    durable.clear_state(PROFILE_BUCKET, clean_uid)

    # 2. Find & delete saved chat_logs files for this contact_ref
    deleted_chat_ids: set[str] = set()
    if chat_log.CHAT_DIR.exists():
        for p in list(chat_log.CHAT_DIR.glob("CH-*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if str(data.get("contact_ref", "")).strip() == clean_uid:
                    cid = str(data.get("chat_id") or p.stem)
                    deleted_chat_ids.add(cid)
                    p.unlink(missing_ok=True)
            except Exception:
                continue

    # 3. Delete persisted Slack conversation histories & chat_id mappings
    saved_convs = durable.load_state("slack_conversations") or {}
    for conv_key, rec in list(saved_convs.items()):
        rec_cid = str(rec.get("chat_id", "")) if isinstance(rec, dict) else ""
        if conv_key == f"dm:{clean_uid}" or (rec_cid and rec_cid in deleted_chat_ids):
            durable.clear_state("slack_conversations", conv_key)

    # 4. Delete identity link in guards.LINKED_CUSTOMERS_FILE
    try:
        with guards._file_lock:
            linked = guards._load_linked_customers()
            if clean_uid in linked:
                del linked[clean_uid]
                guards._save_linked_customers(linked)
    except Exception:
        pass

    # 5. Mark one-way hash in do-not-contact bucket so follow-ups never run again
    uid_hash = hash_user_id(clean_uid)
    durable.save_state(DNC_BUCKET, uid_hash, {"at": time.time()})

    # 6. Cancel & wipe follow-up drafts + write one text-free log entry to followup_log.csv
    wiped = followups.forget_contact_followups(clean_uid, uid_hash)

    return {
        "ok": True,
        "deleted_chats": len(deleted_chat_ids),
        "wiped_followups": wiped,
    }
