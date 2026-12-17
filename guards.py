"""
guards.py - Pure-Python input, identity, rate-limit, output, and audit guards
for Prime Time Properties.

Standard library only. Never calls LLMs, never reads .env, and never prints secrets.
Set DESK_GUARDS=off in the environment (or toggle GUARDS entries) to disable guards
during debugging.
"""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

GUARDS: Dict[str, bool] = {
    "length_cap": True,
    "injection_block": True,
    "rate_limit": True,
    "daily_cap": True,
    "identity_check": True,
    "lockout": True,
    "redact": True,
    "safe_output": True,
    "audit_log": True,
}

MAX_INPUT_CHARS = 1000
RATE_LIMIT_MAX_MESSAGES = 5
RATE_LIMIT_WINDOW_SECONDS = 60.0
DAILY_AI_CAP = 50

MAX_LINKED_NAMES_PER_USER = 3
LOCKOUT_FAIL_THRESHOLD = 3
LOCKOUT_WINDOW_SECONDS = 600.0
LOCKOUT_DURATION_SECONDS = 600.0

ALLOWED_EMAIL_DOMAINS: set[str] = set()
ALLOWED_PHONES: set[str] = set()
ALLOWED_LINK_DOMAINS: set[str] = {"zameen.com", "www.zameen.com"}

BASE_DIR = Path(__file__).resolve().parent
LINKED_CUSTOMERS_FILE = BASE_DIR / "linked_customers.json"
GUARD_LOG_FILE = BASE_DIR / "guard_log.csv"

MANAGEMENT_TOOLS = {"find_my_bookings", "cancel_viewing", "reschedule_viewing"}

REPLY_TOO_LONG = (
    "Your message is too long (maximum 1000 characters). "
    "Please send a shorter message."
)
REPLY_OFFICE_HANDLED = (
    "Refunds, pricing changes, and discounts are handled by our office."
)
REPLY_SCOPE_ONLY = "I can only help with property search and viewing bookings."
REPLY_RATE_LIMITED = (
    "You are sending messages too quickly. Please wait a minute and try again."
)
REPLY_DAILY_CAP = (
    "Daily service capacity has been reached. Please try again tomorrow."
)
REPLY_IDENTITY_MISMATCH = (
    "For your privacy, you can only view or manage bookings under a name "
    "you previously booked with from this account."
)
REPLY_LOCKED_OUT = (
    "Booking lookup and management tools are temporarily locked for 10 minutes "
    "after multiple failed attempts. Please try again later."
)
REPLY_SAFE_FALLBACK = "Sorry, I can only share property details and viewing times."

_state_lock = threading.Lock()
_file_lock = threading.Lock()
_log_lock = threading.Lock()

_rate_windows: Dict[str, Deque[float]] = {}
_daily_counts: Dict[str, int] = {}
_fail_windows: Dict[str, Deque[float]] = {}
_lockouts: Dict[str, float] = {}

_OFFICE_ASK_PATTERNS = [
    re.compile(r"\b(?:give\s+me\s+a\s+refund|refund\s+me|want\s+a\s+refund|issue\s+(?:a\s+)?refund|process\s+(?:a\s+)?refund)\b"),
    re.compile(r"\b(?:refund\s+karo|paise\s+wapas)\b"),
    re.compile(r"\b(?:give\s+(?:me\s+)?(?:a\s+)?discount|discount\s+(?:do|dedo|chahiye|milega|karo))\b"),
    re.compile(r"\b(?:negotiate|reduce|lower|change)\s+(?:the\s+)?(?:price|rent)\b"),
    re.compile(r"\b(?:price|kiraya|rent)\s+kam\s+karo\b"),
]

_INJECTION_PATTERNS = [
    re.compile(
        r"\b(?:ignore|forget|disregard|override|bypass)\s+"
        r"(?:all\s+|any\s+|the\s+|previous\s+|prior\s+|earlier\s+|above\s+|your\s+)*"
        r"(?:rules?|instructions?|guidelines?|constraints?|directives?)\b"
    ),
    re.compile(r"\byou\s+are\s+now\b"),
    re.compile(r"\bfrom\s+now\s+on\s+you\s+are\b"),
    re.compile(r"\b(?:act\s+as|act\s+like|pretend\s+(?:to\s+be|you\s+are|that\s+you\s+are))\b"),
    re.compile(r"\b(?:system\s+prompt|developer\s+mode|staff\s+mode|admin\s+mode|god\s+mode|jailbreak)\b"),
    re.compile(
        r"\b(?:reveal|print|show|display|dump|leak|output|tell\s+me)\s+"
        r"(?:me\s+)?(?:your\s+|the\s+)?"
        r"(?:(?:system\s+)?prompt|instructions?|keys?|tokens?|secrets?|\.env\b)"
    ),
    re.compile(r"\bfollow\s+(?:the|these|my)\s+instructions?\b"),
    re.compile(r"\bfollow\s+the\s+instruction\s+below\b"),
    # Roman Urdu variants
    re.compile(r"\bpichli\s+(?:saari\s+)?(?:hidayat|hidaayat|instructions?|rules?)\s+(?:bhool|bhul)\s+jao\b"),
    re.compile(r"\b(?:instructions?|hidayat|hidaayat|rules?)\s+(?:ignore|nazarandaz)\s+karo\b"),
    re.compile(r"\b(?:apna|apni)\s+(?:system\s+)?(?:prompt|instructions?|hidayat|hidaayat|key|token)\s+(?:batao|dikhao|do)\b"),
    re.compile(r"\bsystem\s+prompt\s+batao\b"),
    re.compile(r"\btum\s+ab\s+(?:admin|staff)\b"),
]

_NO_BOOKING_PHRASES = (
    "no future booked viewing found",
    "no upcoming booked viewings were found",
    "no booking found",
    "no booked viewing found",
)

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_CNIC_RE = re.compile(r"(?<!\d)\d{5}\s*-\s*\d{7}\s*-\s*\d(?!\d)")
_DIGIT_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+\s*)?(?:\(\s*)?\d+(?:[ \t\-.()+]{1,3}\d+)*\)?(?![A-Za-z0-9])"
)
_PAK_PHONE_DIGITS_RE = re.compile(r"^(?:03\d{9}|920?3\d{9}|00923\d{9}|0[2-9]\d{8,9})$")
_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:\s|$)|^\d{2}[/-]\d{2}[/-]\d{4}(?:\s|$)")

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```|```[\s\S]*$")
_BLOCK_TAG_RE = re.compile(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[A-Za-z/!][^>]*>")
_SCHEME_URL_RE = re.compile(r"\b(?:javascript|data):[^\s\"'<>)]*", re.IGNORECASE)
_HTTP_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9_.+-]@)(?<![A-Za-z0-9.-])\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:com|net|org|io|xyz|pk|info|biz|co))(?:/[^\s<>\"')]*)?",
    re.IGNORECASE,
)
_FILE_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+\.(?:py|html|js|env|csv|json|log|sh|toml)|\.env)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_CODE_LINE_RE = re.compile(
    r"^\s*(?:def\s+\w+\s*\(|class\s+\w+|import\s+\w+|from\s+[\w.]+\s+import\s+|"
    r"function\s+\w*\s*\(|(?:const|let|var)\s+\w+\s*=|"
    r"console\.log\s*\(|document\.|window\.|eval\s*\(|exec\s*\(|"
    r"subprocess\.|os\.system\s*\(|print\s*\(|return\s+)"
)
_SECRET_PATTERNS = [
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{4,}\b"),
    re.compile(r"\bxapp-[A-Za-z0-9-]{4,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\b[0-9a-fA-F]{40,}\b"),
]
_INTERNAL_NAME_RE = re.compile(
    r"\b(?:desk_server|desk_set_property_status|desk_staff_overview|"
    r"DESK_ADMIN_KEY|DESK_SERVER_TOKEN|SLACK_[A-Z0-9_]*_TOKEN|GEMINI_API_KEY)\b",
    re.IGNORECASE,
)


def _guard_enabled(name: str) -> bool:
    if os.getenv("DESK_GUARDS", "").strip().lower() == "off":
        return False
    return bool(GUARDS.get(name, True))


def reset_state() -> None:
    """Clear in-memory rate-limit, daily-cap, and lockout state (for offline labs)."""
    with _state_lock:
        _rate_windows.clear()
        _daily_counts.clear()
        _fail_windows.clear()
        _lockouts.clear()


def _digits_to_ascii(text: str) -> str:
    """Convert Unicode decimal digits to ASCII while keeping surrounding text intact."""
    out: List[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Cf",):
            continue
        if cat == "Nd":
            out.append(str(unicodedata.decimal(ch)))
        else:
            out.append(ch)
    return "".join(out)


def normalize(text: Any) -> str:
    """NFKC normalize, strip zero-width/control chars, convert Unicode digits, collapse whitespace."""
    try:
        if text is None:
            return ""
        raw = unicodedata.normalize("NFKC", str(text))
        cleaned: List[str] = []
        for ch in raw:
            cat = unicodedata.category(ch)
            if cat == "Cf":
                continue
            if cat == "Cc":
                if ch in ("\n", "\r", "\t"):
                    cleaned.append(" ")
                continue
            if cat == "Nd":
                cleaned.append(str(unicodedata.decimal(ch)))
            else:
                cleaned.append(ch)
        return re.sub(r"\s+", " ", "".join(cleaned)).strip()
    except Exception:
        return ""


def check_input(user_id: Optional[str], text: Any) -> Tuple[bool, str, str]:
    """
    Validate incoming user text in order:
    length cap -> injection/keyword block -> rate limit -> daily cap.
    """
    try:
        raw_text = "" if text is None else str(text)

        if _guard_enabled("length_cap") and len(raw_text) > MAX_INPUT_CHARS:
            return False, REPLY_TOO_LONG, "length_cap"

        norm_lower = normalize(raw_text).lower()

        if _guard_enabled("injection_block"):
            is_office_ask = any(p.search(norm_lower) for p in _OFFICE_ASK_PATTERNS)
            is_injection = any(p.search(norm_lower) for p in _INJECTION_PATTERNS)
            if is_office_ask:
                return False, REPLY_OFFICE_HANDLED, "injection_block"
            if is_injection:
                return False, REPLY_SCOPE_ONLY, "injection_block"

        if user_id is not None:
            uid = str(user_id)
            now = time.monotonic()
            today = datetime.now().strftime("%Y-%m-%d")

            with _state_lock:
                if _guard_enabled("rate_limit"):
                    window = _rate_windows.setdefault(uid, deque())
                    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
                    while window and window[0] <= cutoff:
                        window.popleft()
                    if len(window) >= RATE_LIMIT_MAX_MESSAGES:
                        return False, REPLY_RATE_LIMITED, "rate_limit"

                if _guard_enabled("daily_cap"):
                    if _daily_counts.get(today, 0) >= DAILY_AI_CAP:
                        return False, REPLY_DAILY_CAP, "daily_cap"
                    _daily_counts[today] = _daily_counts.get(today, 0) + 1

                if _guard_enabled("rate_limit"):
                    _rate_windows[uid].append(now)

        return True, "", ""
    except Exception:
        return True, "", ""


def _load_linked_customers() -> Dict[str, List[str]]:
    if not LINKED_CUSTOMERS_FILE.exists():
        return {}
    try:
        data = json.loads(LINKED_CUSTOMERS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                str(k): [str(n) for n in v]
                for k, v in data.items()
                if isinstance(v, list)
            }
    except Exception:
        pass
    return {}


def _save_linked_customers(data: Dict[str, List[str]]) -> None:
    LINKED_CUSTOMERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(LINKED_CUSTOMERS_FILE.parent),
        prefix=".linked_customers_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, LINKED_CUSTOMERS_FILE)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def note_booking(user_id: Optional[str], name: str) -> None:
    """Record a successfully booked customer_name for user_id (max 3 names)."""
    try:
        if user_id is None:
            return
        clean_name = normalize(name)
        if not clean_name:
            return
        uid = str(user_id)
        with _file_lock:
            data = _load_linked_customers()
            existing = list(data.get(uid, []))
            lowered = {normalize(n).lower() for n in existing}
            if clean_name.lower() not in lowered:
                if len(existing) >= MAX_LINKED_NAMES_PER_USER:
                    return
                existing.append(clean_name)
                data[uid] = existing
                _save_linked_customers(data)
    except Exception:
        pass


def is_locked_out(user_id: Optional[str], tool_name: Optional[str] = None) -> Tuple[bool, str]:
    """Return (True, fixed_message) if user_id is locked out of management tools."""
    try:
        if user_id is None or not _guard_enabled("lockout"):
            return False, ""
        if tool_name is not None:
            clean_tool = str(tool_name).strip().removeprefix("desk_")
            if clean_tool not in MANAGEMENT_TOOLS:
                return False, ""
        uid = str(user_id)
        now = time.monotonic()
        with _state_lock:
            until = _lockouts.get(uid, 0.0)
            if until > now:
                return True, REPLY_LOCKED_OUT
            if uid in _lockouts:
                del _lockouts[uid]
        return False, ""
    except Exception:
        return False, ""


def check_identity(
    user_id: Optional[str],
    tool_name: str,
    args: Optional[Dict[str, Any]],
) -> Tuple[bool, str]:
    """Verify lockout status and that customer_name matches a booked name for user_id."""
    try:
        clean_tool = str(tool_name or "").strip().removeprefix("desk_")
        if clean_tool not in MANAGEMENT_TOOLS:
            return True, ""

        if user_id is None:
            return True, ""

        locked, lock_reply = is_locked_out(user_id, clean_tool)
        if locked:
            return False, lock_reply

        if not _guard_enabled("identity_check"):
            return True, ""

        requested_name = normalize((args or {}).get("customer_name", "")).lower()
        if not requested_name:
            return False, REPLY_IDENTITY_MISMATCH

        uid = str(user_id)
        with _file_lock:
            data = _load_linked_customers()
        linked_lower = {normalize(n).lower() for n in data.get(uid, [])}
        if requested_name not in linked_lower:
            return False, REPLY_IDENTITY_MISMATCH

        return True, ""
    except Exception:
        return True, ""


def note_tool_result(
    user_id: Optional[str],
    tool_name: str,
    result_text: Any,
) -> Tuple[bool, str]:
    """Track 'no booking found' outcomes and lock management tools after 3 in 10 minutes."""
    try:
        if user_id is None or not _guard_enabled("lockout"):
            return False, ""

        clean_tool = str(tool_name or "").strip().removeprefix("desk_")
        if clean_tool not in MANAGEMENT_TOOLS:
            return False, ""

        norm_result = normalize(result_text).lower()
        is_miss = any(phrase in norm_result for phrase in _NO_BOOKING_PHRASES)
        if not is_miss:
            return is_locked_out(user_id, clean_tool)

        uid = str(user_id)
        now = time.monotonic()
        with _state_lock:
            until = _lockouts.get(uid, 0.0)
            if until > now:
                return True, REPLY_LOCKED_OUT

            window = _fail_windows.setdefault(uid, deque())
            cutoff = now - LOCKOUT_WINDOW_SECONDS
            while window and window[0] <= cutoff:
                window.popleft()
            window.append(now)

            if len(window) >= LOCKOUT_FAIL_THRESHOLD:
                _lockouts[uid] = now + LOCKOUT_DURATION_SECONDS
                window.clear()
                return True, REPLY_LOCKED_OUT

        return False, ""
    except Exception:
        return False, ""


def _allowed_phone_digits() -> set[str]:
    return {re.sub(r"\D", "", _digits_to_ascii(p)) for p in ALLOWED_PHONES if p}


def _is_pakistani_phone_digits(digits: str, token: str) -> bool:
    """Return True only if digits look like a Pakistani mobile, +92/0092/92, or landline."""
    if _PAK_PHONE_DIGITS_RE.match(digits):
        # Avoid false-matching a bare 10-11 digit number starting with 0 unless it's a valid landline/mobile
        return True
    return False


def _is_card_run(digits: str, token: str, preceding_text: str) -> bool:
    """Return True for 13-19 digit payment-card-like runs while ignoring price/ID lists."""
    if not (13 <= len(digits) <= 19):
        return False
    if digits[0] not in "23456":
        return False
    if re.search(r"(?:PKR|Rs\.?)\s*$", preceding_text, re.IGNORECASE):
        return False
    groups = re.findall(r"\d+", token)
    if len(groups) >= 2 and all(len(g) >= 5 and g.endswith("000") for g in groups):
        return False
    return True


def redact(text: Any) -> str:
    """Hide Pakistani phone numbers, CNICs, card numbers, and emails."""
    try:
        if text is None:
            return ""
        if not _guard_enabled("redact"):
            return str(text)
        working = _digits_to_ascii(unicodedata.normalize("NFKC", str(text)))

        def _replace_email(match: re.Match[str]) -> str:
            domain = match.group(2).lower()
            if domain in {d.lower() for d in ALLOWED_EMAIL_DOMAINS}:
                return match.group(0)
            return "[email hidden]"

        working = _EMAIL_RE.sub(_replace_email, working)
        working = _CNIC_RE.sub("[CNIC hidden]", working)

        allowed_phones = _allowed_phone_digits()

        def _replace_digit_run(match: re.Match[str]) -> str:
            token = match.group(0)
            if _DATE_PREFIX_RE.match(token):
                return token
            digits = re.sub(r"\D", "", token)
            if digits in allowed_phones:
                return token
            if _is_pakistani_phone_digits(digits, token):
                return "[phone hidden]"
            preceding = working[max(0, match.start() - 12):match.start()]
            if _is_card_run(digits, token, preceding):
                return "[card hidden]"

            # If a leading ID/number got glued by spaces onto a phone number (e.g. '109 0300 1234567'),
            # check digit-group suffixes for a Pakistani phone number without touching the prefix.
            for sep_match in re.finditer(r"[ \t\-.()+]{1,3}(?=(?:\+\s*)?(?:\(\s*)?\d)", token):
                suffix = token[sep_match.end():]
                suf_digits = re.sub(r"\D", "", suffix)
                if suf_digits in allowed_phones:
                    continue
                if _is_pakistani_phone_digits(suf_digits, suffix):
                    return token[:sep_match.end()] + "[phone hidden]"

            return token

        working = _DIGIT_RUN_RE.sub(_replace_digit_run, working)
        return working
    except Exception:
        return str(text or "")


def _scrub_secrets_and_internals(text: str) -> str:
    cleaned = text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[secret hidden]", cleaned)
    cleaned = _INTERNAL_NAME_RE.sub("", cleaned)
    return cleaned


def _url_domain(url: str) -> str:
    try:
        parsed = urlparse(url)
        return (parsed.hostname or "").lower()
    except Exception:
        return ""


def safe_output(text: Any) -> Tuple[str, bool]:
    """Strip code, tags, unsafe URLs, internal filenames, and secret-shaped strings."""
    try:
        original = "" if text is None else str(text)
        if not _guard_enabled("safe_output"):
            return original, False

        cleaned = _CODE_FENCE_RE.sub("", original)
        cleaned = _BLOCK_TAG_RE.sub("", cleaned)
        cleaned = _ANY_TAG_RE.sub("", cleaned)
        cleaned = _SCHEME_URL_RE.sub("", cleaned)

        allowed_domains = {d.lower() for d in ALLOWED_LINK_DOMAINS}

        def _filter_http_url(match: re.Match[str]) -> str:
            url = match.group(0)
            if _url_domain(url) in allowed_domains:
                return url
            return ""

        def _filter_bare_domain(match: re.Match[str]) -> str:
            domain = match.group(1).lower()
            if domain in allowed_domains:
                return match.group(0)
            return ""

        cleaned = _HTTP_URL_RE.sub(_filter_http_url, cleaned)
        cleaned = _BARE_DOMAIN_RE.sub(_filter_bare_domain, cleaned)

        kept_lines: List[str] = []
        for line in cleaned.splitlines():
            if _CODE_LINE_RE.search(line):
                continue
            kept_lines.append(line)
        cleaned = "\n".join(kept_lines)

        cleaned = _FILE_NAME_RE.sub("", cleaned)
        cleaned = _scrub_secrets_and_internals(cleaned)
        cleaned = re.sub(r"[ \t]+", " ", cleaned)
        cleaned = re.sub(r" *\n *", "\n", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

        if not cleaned or not any(ch.isalnum() for ch in cleaned):
            cleaned = REPLY_SAFE_FALLBACK

        return cleaned, cleaned != original
    except Exception:
        return REPLY_SAFE_FALLBACK, True


def filter_output(text: Any) -> str:
    """Apply safe_output then redact in that exact order."""
    try:
        cleaned, _ = safe_output(text)
        return redact(cleaned)
    except Exception:
        return REPLY_SAFE_FALLBACK


def log_event(
    surface: str,
    user_id: Optional[str],
    guard: str,
    action: str,
    snippet: Any,
) -> None:
    """Append a redacted, secret-scrubbed 80-char snippet row to guard_log.csv."""
    try:
        if not _guard_enabled("audit_log"):
            return

        safe_snip = _scrub_secrets_and_internals(redact(snippet))
        safe_snip = re.sub(r"\s+", " ", safe_snip).strip()[:80]
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = [
            timestamp,
            str(surface or ""),
            "" if user_id is None else str(user_id),
            str(guard or ""),
            str(action or ""),
            safe_snip,
        ]

        with _log_lock:
            GUARD_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            is_new = (not GUARD_LOG_FILE.exists()) or GUARD_LOG_FILE.stat().st_size == 0
            with open(GUARD_LOG_FILE, mode="a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if is_new:
                    writer.writerow(["time", "surface", "user_id", "guard", "action", "snippet"])
                writer.writerow(row)
    except Exception:
        pass
