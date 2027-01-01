"""
ai_usage.py - Fail-safe Gemini token & cost tracking and single-owner area attribution.

Stores append-only metadata records (no prompt/message text or PII) under a thread + file
lock in Asia/Karachi time. Never breaks live chats, Slack, follow-ups, or RAG on error.
"""

from __future__ import annotations

import contextvars
import json
import math
import os
import re
import tempfile
import threading
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

import agent
import chat_log

BASE_DIR = Path(__file__).resolve().parent
AI_PRICING_PATH = BASE_DIR / "ai_pricing.json"
AI_USAGE_LOG = BASE_DIR / "ai_usage_log.jsonl"
AI_EXCHANGE_RATE_PATH = BASE_DIR / "ai_exchange_rate.json"
EXCHANGE_RATE_API_URL = "https://open.er-api.com/v6/latest/USD"
EXCHANGE_RATE_ATTRIBUTION_URL = "https://www.exchangerate-api.com"
EXCHANGE_RATE_TIMEOUT_SECONDS = 3

TIMEZONE = "Asia/Karachi"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
UNASSIGNED_LABEL = "Unassigned / Shared"
SUPER_ADMIN_LABEL = "Super Admin"
STAFF_ASSISTANT_SOURCE = "staff_assistant"

_log_lock = threading.RLock()
_rate_lock = threading.RLock()

_usage_ctx: contextvars.ContextVar[Tuple[str, str, str]] = contextvars.ContextVar(
    "ai_usage_ctx",
    default=("", "", ""),
)


def now_karachi(now: Optional[datetime] = None) -> datetime:
    """Return timezone-aware datetime in Asia/Karachi."""
    tz = ZoneInfo(TIMEZONE)
    if now is None:
        return datetime.now(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def format_timestamp(now: Optional[datetime] = None) -> str:
    """Format timestamp string in Asia/Karachi."""
    return now_karachi(now).strftime(TIME_FORMAT)


def get_usage_context() -> Tuple[str, str]:
    """Return current (source, chat_id) context tuple."""
    try:
        src, cid, _staff = _usage_ctx.get()
        return (src, cid)
    except Exception:
        return ("", "")


def get_usage_staff_user() -> str:
    """Return current staff_user context string (agent name or 'Super Admin')."""
    try:
        _src, _cid, staff = _usage_ctx.get()
        return staff
    except Exception:
        return ""


def enter_usage_context(
    source: str = "",
    chat_id: str = "",
    staff_user: str = "",
) -> contextvars.Token:
    """Bind (source, chat_id, staff_user) context and return reset token for try/finally blocks."""
    prev_source, prev_chat_id = get_usage_context()
    prev_staff = get_usage_staff_user()
    new_source = str(source or prev_source or "").strip()
    new_chat_id = str(chat_id if chat_id != "" else prev_chat_id).strip()
    new_staff = str(staff_user if staff_user != "" else prev_staff).strip()
    return _usage_ctx.set((new_source, new_chat_id, new_staff))


def exit_usage_context(token: Optional[contextvars.Token]) -> None:
    """Restore previous usage context safely."""
    if token is None:
        return
    try:
        _usage_ctx.reset(token)
    except Exception:
        pass


@contextmanager
def usage_context(source: str = "", chat_id: str = "", staff_user: str = "") -> Iterator[None]:
    """Temporarily bind (source, chat_id, staff_user) metadata for nested Gemini / RAG calls."""
    token = enter_usage_context(source=source, chat_id=chat_id, staff_user=staff_user)
    try:
        yield
    finally:
        exit_usage_context(token)


def _sanitize_short_id(val: Any, max_len: int = 80) -> str:
    """Strip newlines/control chars so only short identifiers are written to log."""
    raw = re.sub(r"[\r\n\t]+", " ", str(val or "")).strip()
    return raw[:max_len]


def _read_attr_or_key(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _to_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = int(val)
        return max(0, num)
    except (TypeError, ValueError):
        return None


def extract_usage_tokens(response: Any, is_embedding: bool = False) -> Dict[str, Any]:
    """
    Extract token counts from Gemini response.usage_metadata.
    - Generation: output_tokens = candidates_token_count + thoughts_token_count.
    - Embedding: if response lacks token counts, marks tokens_known=False (NEVER 0).
    """
    usage = _read_attr_or_key(response, "usage_metadata")
    if usage is None:
        return {
            "input_tokens": None,
            "output_tokens": None,
            "cached_tokens": None,
            "tokens_known": False,
        }

    prompt_tok = _to_nonneg_int(_read_attr_or_key(usage, "prompt_token_count"))
    total_tok = _to_nonneg_int(_read_attr_or_key(usage, "total_token_count"))
    candidates_tok = _to_nonneg_int(_read_attr_or_key(usage, "candidates_token_count"))
    thoughts_tok = _to_nonneg_int(_read_attr_or_key(usage, "thoughts_token_count"))
    cached_tok = _to_nonneg_int(_read_attr_or_key(usage, "cached_content_token_count"))

    if is_embedding:
        tok = prompt_tok if prompt_tok is not None else total_tok
        if tok is None:
            return {
                "input_tokens": None,
                "output_tokens": None,
                "cached_tokens": None,
                "tokens_known": False,
            }
        return {
            "input_tokens": tok,
            "output_tokens": 0,
            "cached_tokens": 0,
            "tokens_known": True,
        }

    if (
        prompt_tok is None
        and candidates_tok is None
        and thoughts_tok is None
        and cached_tok is None
        and total_tok is None
    ):
        return {
            "input_tokens": None,
            "output_tokens": None,
            "cached_tokens": None,
            "tokens_known": False,
        }

    in_tok = prompt_tok if prompt_tok is not None else 0
    if candidates_tok is None and thoughts_tok is None and total_tok is not None:
        out_tok = max(0, total_tok - in_tok)
    else:
        out_tok = (candidates_tok or 0) + (thoughts_tok or 0)
    c_tok = cached_tok or 0
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cached_tokens": c_tok,
        "tokens_known": True,
    }


def load_pricing_config(pricing_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load ai_pricing.json safely; returns empty models dict if missing/invalid."""
    path = pricing_path or AI_PRICING_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"pricing_url": "", "usd_to_pkr": None, "models": {}}


def _load_rate_state(rate_path: Optional[Path] = None) -> Dict[str, Any]:
    path = rate_path or AI_EXCHANGE_RATE_PATH
    with _rate_lock:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_rate_state(state: Dict[str, Any], rate_path: Optional[Path] = None) -> None:
    path = rate_path or AI_EXCHANGE_RATE_PATH
    with _rate_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.stem}_",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)


def _fetch_usd_to_pkr_once() -> Optional[float]:
    """Fetch latest USD->PKR rate from ExchangeRate-API with a 3s timeout; returns None on error."""
    try:
        req = urllib.request.Request(
            EXCHANGE_RATE_API_URL,
            headers={"User-Agent": "PrimeTimeProperties/1.0"},
        )
        with urllib.request.urlopen(req, timeout=EXCHANGE_RATE_TIMEOUT_SECONDS) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        raw_pkr = (payload.get("rates") or {}).get("PKR")
        rate = float(raw_pkr)
        if math.isfinite(rate) and rate > 0:
            return rate
    except Exception:
        pass
    return None


def resolve_usd_to_pkr(
    allow_fetch: bool = True,
    now: Optional[datetime] = None,
    pricing_path: Optional[Path] = None,
    rate_path: Optional[Path] = None,
    fetcher: Optional[Callable[[], Optional[float]]] = None,
) -> Dict[str, Any]:
    """
    Resolve active USD->PKR rate cleanly (dashboard only when allow_fetch=True; never during chat):
      1. Manual Super Admin override (if active)
      2. Today's cached auto rate (Asia/Karachi)
      3. Fetch from open.er-api.com (timeout=3s, at most once/day) and cache
      4. Last saved cached rate on failure
      5. Fallback usd_to_pkr in ai_pricing.json
    """
    cur_now = now_karachi(now)
    today_str = cur_now.strftime("%Y-%m-%d")
    state = _load_rate_state(rate_path=rate_path)

    manual_raw = state.get("manual_rate")
    try:
        if manual_raw is not None:
            manual_val = float(manual_raw)
            if math.isfinite(manual_val) and manual_val > 0:
                return {
                    "rate": manual_val,
                    "mode": "manual",
                    "date": str(state.get("manual_date") or today_str),
                    "is_manual": True,
                }
    except (TypeError, ValueError):
        pass

    cached_val: Optional[float] = None
    cached_date = str(state.get("date") or "").strip()
    try:
        if state.get("rate") is not None:
            cand = float(state["rate"])
            if math.isfinite(cand) and cand > 0:
                cached_val = cand
    except (TypeError, ValueError):
        cached_val = None

    if cached_val is not None and cached_date == today_str:
        return {
            "rate": cached_val,
            "mode": "auto_cached_today",
            "date": cached_date,
            "is_manual": False,
        }

    if allow_fetch:
        fetch_fn = fetcher or _fetch_usd_to_pkr_once
        fetched = None
        try:
            fetched = fetch_fn()
        except Exception:
            fetched = None
        if fetched is not None:
            try:
                f_val = float(fetched)
                if math.isfinite(f_val) and f_val > 0:
                    new_state = dict(state)
                    new_state["rate"] = f_val
                    new_state["date"] = today_str
                    new_state["fetched_at"] = format_timestamp(cur_now)
                    try:
                        _save_rate_state(new_state, rate_path=rate_path)
                    except Exception:
                        pass
                    return {
                        "rate": f_val,
                        "mode": "auto_fetched",
                        "date": today_str,
                        "is_manual": False,
                    }
            except (TypeError, ValueError):
                pass

    if cached_val is not None:
        return {
            "rate": cached_val,
            "mode": "auto_stale_cache",
            "date": cached_date or today_str,
            "is_manual": False,
        }

    cfg = load_pricing_config(pricing_path=pricing_path)
    cfg_val: Optional[float] = None
    try:
        if cfg.get("usd_to_pkr") is not None:
            cand_cfg = float(cfg["usd_to_pkr"])
            if math.isfinite(cand_cfg) and cand_cfg > 0:
                cfg_val = cand_cfg
    except (TypeError, ValueError):
        cfg_val = None

    return {
        "rate": cfg_val,
        "mode": "config_fallback",
        "date": today_str,
        "is_manual": False,
    }


def set_manual_exchange_rate(
    value: Any,
    now: Optional[datetime] = None,
    rate_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate and save a Super Admin manual USD->PKR override rate (> 0)."""
    raw_str = str(value or "").strip().replace(",", "")
    if not raw_str:
        return {"status": "error", "message": "Enter a positive numeric USD to PKR rate."}
    try:
        num = float(raw_str)
    except ValueError:
        return {"status": "error", "message": "USD to PKR rate must be a valid number."}
    if not math.isfinite(num) or num <= 0:
        return {"status": "error", "message": "USD to PKR rate must be greater than zero."}

    cur_now = now_karachi(now)
    date_str = cur_now.strftime("%Y-%m-%d")
    state = _load_rate_state(rate_path=rate_path)
    state["manual_rate"] = round(num, 4)
    state["manual_date"] = date_str
    state["manual_set_at"] = format_timestamp(cur_now)
    _save_rate_state(state, rate_path=rate_path)
    return {"status": "success", "rate": state["manual_rate"], "date": date_str}


def clear_manual_exchange_rate(rate_path: Optional[Path] = None) -> Dict[str, Any]:
    """Remove manual USD->PKR override and switch back to daily auto rate."""
    state = _load_rate_state(rate_path=rate_path)
    for k in ("manual_rate", "manual_date", "manual_set_at"):
        state.pop(k, None)
    _save_rate_state(state, rate_path=rate_path)
    return {"status": "success", "message": "Switched back to automatic daily USD to PKR rate."}


def get_model_rates(model: str, pricing: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, float]]:
    """Return USD-per-1M rates for `model`, or None when unlisted/incomplete."""
    cfg = pricing if pricing is not None else load_pricing_config()
    models = cfg.get("models")
    if not isinstance(models, dict):
        return None
    clean_model = str(model or "").strip()
    if not clean_model:
        return None
    entry = models.get(clean_model)
    if not isinstance(entry, dict):
        return None
    try:
        inp = entry.get("input_per_1m")
        out = entry.get("output_per_1m")
        cached = entry.get("cached_per_1m", 0.0)
        if inp is None or out is None:
            return None
        if cached is None:
            cached = 0.0
        return {
            "input_per_1m": float(inp),
            "output_per_1m": float(out),
            "cached_per_1m": float(cached),
        }
    except (TypeError, ValueError):
        return None


def log_gemini_usage(
    model: str,
    response: Any = None,
    *,
    source: str = "",
    chat_id: str = "",
    staff_user: str = "",
    is_embedding: bool = False,
    now: Optional[datetime] = None,
    log_path: Optional[Path] = None,
) -> bool:
    """
    Append one Gemini usage metadata record to ai_usage_log.jsonl using RLock + flock.
    Never raises or disrupts callers if logging fails.
    """
    try:
        ctx_source, ctx_chat_id = get_usage_context()
        ctx_staff = get_usage_staff_user()
        clean_source = _sanitize_short_id(source or ctx_source or ("rag_embed" if is_embedding else "unknown"), max_len=40)
        clean_chat_id = _sanitize_short_id(chat_id if chat_id != "" else ctx_chat_id, max_len=64)
        clean_staff = _sanitize_short_id(staff_user if staff_user != "" else ctx_staff, max_len=64)
        clean_model = _sanitize_short_id(model, max_len=80)
        tok = extract_usage_tokens(response, is_embedding=is_embedding)

        record = {
            "timestamp": format_timestamp(now),
            "chat_id": clean_chat_id,
            "model": clean_model,
            "source": clean_source,
            "input_tokens": tok["input_tokens"],
            "output_tokens": tok["output_tokens"],
            "cached_tokens": tok["cached_tokens"],
            "tokens_known": bool(tok["tokens_known"]),
        }
        if clean_staff:
            record["staff_user"] = clean_staff

        target_path = log_path or AI_USAGE_LOG
        line = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"
        with _log_lock:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with open(target_path, mode="a", encoding="utf-8") as f:
                if fcntl is not None:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                try:
                    f.write(line)
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    if fcntl is not None:
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return True
    except Exception:
        return False


def load_usage_records(log_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Read all valid usage JSONL records in order; returns [] if absent or unreadable."""
    target_path = log_path or AI_USAGE_LOG
    if not target_path.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        with _log_lock:
            with open(target_path, mode="r", encoding="utf-8") as f:
                if fcntl is not None:
                    fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                try:
                    for raw_line in f:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                            if isinstance(item, dict):
                                out.append(item)
                        except Exception:
                            continue
                finally:
                    if fcntl is not None:
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:
        return []
    return out


def get_tracking_started_at(records: Optional[List[Dict[str, Any]]] = None, log_path: Optional[Path] = None) -> Optional[str]:
    """Return earliest Asia/Karachi timestamp from logged usage records, or None if none exist."""
    rows = records if records is not None else load_usage_records(log_path=log_path)
    timestamps = [str(r.get("timestamp", "")).strip() for r in rows if str(r.get("timestamp", "")).strip()]
    return min(timestamps) if timestamps else None


def calculate_record_cost(
    record: Dict[str, Any],
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Compute estimated USD & PKR cost for one usage record.
    Returns cost_known=False and cost_label='cost unknown' when rates or tokens are missing (never 0).
    """
    cfg = pricing if pricing is not None else load_pricing_config()
    rates = get_model_rates(str(record.get("model", "")), pricing=cfg)
    tokens_known = bool(record.get("tokens_known", record.get("input_tokens") is not None))

    if rates is None or not tokens_known or record.get("input_tokens") is None:
        return {
            "cost_known": False,
            "usd": None,
            "pkr": None,
            "cost_label": "cost unknown",
            "tokens_known": tokens_known,
        }

    in_tok = max(0, int(record.get("input_tokens") or 0))
    out_tok = max(0, int(record.get("output_tokens") or 0))
    cached_tok = max(0, min(in_tok, int(record.get("cached_tokens") or 0)))
    non_cached_in = max(0, in_tok - cached_tok)

    usd = (
        non_cached_in * rates["input_per_1m"]
        + cached_tok * rates["cached_per_1m"]
        + out_tok * rates["output_per_1m"]
    ) / 1_000_000.0

    fx = usd_to_pkr if usd_to_pkr is not None else cfg.get("usd_to_pkr")
    try:
        fx_val = float(fx) if fx is not None else None
    except (TypeError, ValueError):
        fx_val = None

    pkr = (usd * fx_val) if (fx_val is not None and fx_val > 0) else None
    return {
        "cost_known": True,
        "usd": usd,
        "pkr": pkr,
        "cost_label": "estimated",
        "tokens_known": True,
    }


def _covers_area(areas_text: str, prop_area: str) -> bool:
    """Same area-matching rule as agent.agents_for_area() / admin.covers()."""
    target = str(prop_area or "").strip().lower()
    if not target:
        return False
    areas = [x.strip().lower() for x in str(areas_text or "").split(";") if x.strip()]
    return any(target == x or target in x or x in target for x in areas)


def resolve_chat_owner(
    chat: Optional[Dict[str, Any]],
    agents: List[Dict[str, Any]],
    prop_area_by_id: Optional[Dict[str, str]] = None,
) -> str:
    """
    Single-owner attribution:
    - Exactly 1 agent covering the chat's areas -> that agent's name.
    - 0 covering agents, 2+ covering agents, or missing chat -> 'Unassigned / Shared'.
    Never attributes one chat to multiple agents.
    """
    if not isinstance(chat, dict):
        return UNASSIGNED_LABEL
    c_areas = chat_log.chat_areas(chat, prop_area_by_id=prop_area_by_id)
    if not c_areas:
        return UNASSIGNED_LABEL

    matched_agents: List[str] = []
    seen_lower: set[str] = set()
    for ag in agents:
        ag_name = str(ag.get("agent_name", "")).strip()
        ag_areas = str(ag.get("areas", ""))
        if not ag_name or ag_name.lower() in seen_lower:
            continue
        if any(_covers_area(ag_areas, ca) for ca in c_areas):
            seen_lower.add(ag_name.lower())
            matched_agents.append(ag_name)

    if len(matched_agents) == 1:
        return matched_agents[0]
    return UNASSIGNED_LABEL


def build_chat_owner_map(
    chats: Optional[List[Dict[str, Any]]] = None,
    agents: Optional[List[Dict[str, Any]]] = None,
    prop_area_by_id: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Map chat_id -> single owner name or 'Unassigned / Shared'."""
    all_chats = chat_log.load_chats() if chats is None else chats
    all_agents = agent.load_agents() if agents is None else agents
    if prop_area_by_id is None:
        prop_area_by_id = chat_log._load_property_area_map()
    return {
        str(c.get("chat_id", "")).strip(): resolve_chat_owner(c, all_agents, prop_area_by_id)
        for c in all_chats
        if str(c.get("chat_id", "")).strip()
    }


def _empty_bucket() -> Dict[str, Any]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "total_tokens": 0,
        "known_token_calls": 0,
        "unknown_token_calls": 0,
        "usd": 0.0,
        "pkr": 0.0,
        "known_cost_calls": 0,
        "unknown_cost_calls": 0,
        "has_unknown_cost": False,
        "has_unknown_tokens": False,
        "calls": 0,
    }


def _accumulate_record(
    bucket: Dict[str, Any],
    rec: Dict[str, Any],
    pricing: Dict[str, Any],
    usd_to_pkr: Optional[float],
) -> None:
    bucket["calls"] += 1
    tokens_known = bool(rec.get("tokens_known", rec.get("input_tokens") is not None))
    if tokens_known and rec.get("input_tokens") is not None:
        in_tok = max(0, int(rec.get("input_tokens") or 0))
        out_tok = max(0, int(rec.get("output_tokens") or 0))
        c_tok = max(0, int(rec.get("cached_tokens") or 0))
        bucket["input_tokens"] += in_tok
        bucket["output_tokens"] += out_tok
        bucket["cached_tokens"] += c_tok
        bucket["total_tokens"] += in_tok + out_tok
        bucket["known_token_calls"] += 1
    else:
        bucket["unknown_token_calls"] += 1
        bucket["has_unknown_tokens"] = True

    cost_info = calculate_record_cost(rec, pricing=pricing, usd_to_pkr=usd_to_pkr)
    if cost_info["cost_known"] and cost_info["usd"] is not None:
        bucket["usd"] += float(cost_info["usd"])
        if cost_info["pkr"] is not None:
            bucket["pkr"] += float(cost_info["pkr"])
        bucket["known_cost_calls"] += 1
    else:
        bucket["unknown_cost_calls"] += 1
        bucket["has_unknown_cost"] = True


def summarize_chat_usage(
    records: Optional[List[Dict[str, Any]]] = None,
    *,
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
    log_path: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Aggregate usage & estimated cost per non-empty chat_id (customer chats only)."""
    cfg = pricing if pricing is not None else load_pricing_config()
    raw_rows = records if records is not None else load_usage_records(log_path=log_path)
    rows = [r for r in raw_rows if str(r.get("source", "")).strip() != STAFF_ASSISTANT_SOURCE]
    by_chat: Dict[str, Dict[str, Any]] = {}
    for rec in rows:
        cid = str(rec.get("chat_id", "")).strip()
        if not cid:
            continue
        if cid not in by_chat:
            bucket = _empty_bucket()
            bucket["chat_id"] = cid
            bucket["last_timestamp"] = str(rec.get("timestamp", "")).strip()
            bucket["models"] = set()
            by_chat[cid] = bucket
        bucket = by_chat[cid]
        _accumulate_record(bucket, rec, cfg, usd_to_pkr)
        ts = str(rec.get("timestamp", "")).strip()
        if ts and ts > bucket.get("last_timestamp", ""):
            bucket["last_timestamp"] = ts
        m = str(rec.get("model", "")).strip()
        if m:
            bucket["models"].add(m)
    for bucket in by_chat.values():
        bucket["models"] = sorted(bucket["models"])
    return by_chat


def summarize_agent_usage(
    agent_name: str,
    *,
    records: Optional[List[Dict[str, Any]]] = None,
    chats: Optional[List[Dict[str, Any]]] = None,
    agents: Optional[List[Dict[str, Any]]] = None,
    prop_area_by_id: Optional[Dict[str, str]] = None,
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
    now: Optional[datetime] = None,
    log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Summarize Today, This Month, chat count, average/chat, and Top 5 costliest chats for one agent."""
    cfg = pricing if pricing is not None else load_pricing_config()
    all_raw = records if records is not None else load_usage_records(log_path=log_path)
    rows = [r for r in all_raw if str(r.get("source", "")).strip() != STAFF_ASSISTANT_SOURCE]
    owner_map = build_chat_owner_map(chats=chats, agents=agents, prop_area_by_id=prop_area_by_id)
    cur_now = now_karachi(now)
    today_prefix = cur_now.strftime("%Y-%m-%d")
    month_prefix = cur_now.strftime("%Y-%m")

    target = str(agent_name or "").strip().lower()
    agent_rows = [
        r for r in rows
        if (cid := str(r.get("chat_id", "")).strip())
        and owner_map.get(cid, UNASSIGNED_LABEL).strip().lower() == target
    ]

    today_bucket = _empty_bucket()
    month_bucket = _empty_bucket()
    month_chat_ids: set[str] = set()
    by_chat = summarize_chat_usage(agent_rows, pricing=cfg, usd_to_pkr=usd_to_pkr)

    for r in agent_rows:
        ts = str(r.get("timestamp", "")).strip()
        if ts.startswith(today_prefix):
            _accumulate_record(today_bucket, r, cfg, usd_to_pkr)
        if ts.startswith(month_prefix):
            _accumulate_record(month_bucket, r, cfg, usd_to_pkr)
            month_chat_ids.add(str(r.get("chat_id", "")).strip())

    num_chats = len(by_chat)
    total_usd = sum(b["usd"] for b in by_chat.values())
    total_pkr = sum(b["pkr"] for b in by_chat.values())
    total_tokens = sum(b["total_tokens"] for b in by_chat.values())
    avg_tokens = (total_tokens / num_chats) if num_chats else 0.0
    avg_usd = (total_usd / num_chats) if num_chats else 0.0
    avg_pkr = (total_pkr / num_chats) if num_chats else 0.0

    top_chats = sorted(
        by_chat.values(),
        key=lambda b: (b["usd"], b["total_tokens"]),
        reverse=True,
    )[:5]

    return {
        "agent_name": agent_name,
        "tracking_started_at": get_tracking_started_at(rows),
        "today": today_bucket,
        "this_month": {**month_bucket, "chat_count": len(month_chat_ids)},
        "chat_count": num_chats,
        "avg_per_chat": {
            "tokens": avg_tokens,
            "usd": avg_usd,
            "pkr": avg_pkr,
            "has_unknown_cost": any(b["has_unknown_cost"] for b in by_chat.values()),
            "has_unknown_tokens": any(b["has_unknown_tokens"] for b in by_chat.values()),
        },
        "top_chats": top_chats,
    }


def format_tokens_display(bucket: Optional[Dict[str, Any]]) -> str:
    """Format token count cleanly without pretending unknown embedding tokens are zero."""
    if not bucket or int(bucket.get("calls", 0)) == 0:
        return "0 tokens"
    tot = int(bucket.get("total_tokens", 0))
    has_unk = bool(bucket.get("has_unknown_tokens"))
    if has_unk and tot == 0:
        return "tokens unknown"
    if has_unk:
        return f"{tot:,} tokens (+ unknown)"
    return f"{tot:,} tokens"


def format_cost_display(
    bucket: Optional[Dict[str, Any]],
    *,
    show_pkr: bool = True,
) -> Tuple[str, str]:
    """
    Format Estimated USD and PKR cost strings cleanly.
    Never returns '$0' or 'PKR 0' for unpriced or unknown-token calls.
    """
    if not bucket or int(bucket.get("calls", 0)) == 0:
        return ("$0.00", "PKR 0.00" if show_pkr else "")
    known_cost_calls = int(bucket.get("known_cost_calls", 0))
    has_unk_cost = bool(bucket.get("has_unknown_cost"))
    if has_unk_cost and known_cost_calls == 0:
        return ("cost unknown", "cost unknown" if show_pkr else "")

    usd = float(bucket.get("usd", 0.0))
    pkr = float(bucket.get("pkr", 0.0))
    suffix = " (+ unknown)" if has_unk_cost else ""
    usd_str = f"Estimated ${usd:.4f}{suffix}"
    pkr_str = f"PKR {pkr:,.2f}{suffix}" if show_pkr else ""
    return (usd_str, pkr_str)


def format_chat_usage_badge(usage_entry: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Produce concise display strings for Conversations cards and headers."""
    if not usage_entry or int(usage_entry.get("calls", 0)) == 0:
        return {
            "tokens_text": "0 tokens",
            "cost_text": "No tracked usage yet",
            "usd_text": "",
            "pkr_text": "",
        }
    tok_text = format_tokens_display(usage_entry)
    usd_str, pkr_str = format_cost_display(usage_entry, show_pkr=True)
    if usd_str == "cost unknown":
        cost_text = "cost unknown"
    else:
        cost_text = f"{usd_str} ({pkr_str})" if pkr_str else usd_str
    return {
        "tokens_text": tok_text,
        "cost_text": cost_text,
        "usd_text": usd_str,
        "pkr_text": pkr_str,
    }


def summarize_super_admin_usage(
    *,
    month: Optional[str] = None,
    records: Optional[List[Dict[str, Any]]] = None,
    chats: Optional[List[Dict[str, Any]]] = None,
    agents: Optional[List[Dict[str, Any]]] = None,
    prop_area_by_id: Optional[Dict[str, str]] = None,
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
    log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Summarize usage & estimated costs across all agents + 'Unassigned / Shared'
    such that overall totals ALWAYS equal the exact sum of every row.
    """
    cfg = pricing if pricing is not None else load_pricing_config()
    all_raw = records if records is not None else load_usage_records(log_path=log_path)
    all_rows = [r for r in all_raw if str(r.get("source", "")).strip() != STAFF_ASSISTANT_SOURCE]
    all_agents = agent.load_agents() if agents is None else agents
    owner_map = build_chat_owner_map(chats=chats, agents=all_agents, prop_area_by_id=prop_area_by_id)

    clean_month = str(month or "").strip()
    if clean_month and clean_month.lower() != "all":
        filtered_rows = [r for r in all_rows if str(r.get("timestamp", "")).strip().startswith(clean_month)]
    else:
        filtered_rows = list(all_rows)

    row_buckets: Dict[str, Dict[str, Any]] = {}
    for ag in all_agents:
        ag_name = str(ag.get("agent_name", "")).strip()
        if ag_name and ag_name not in row_buckets:
            row_buckets[ag_name] = {**_empty_bucket(), "owner": ag_name, "chats": set()}
    row_buckets[UNASSIGNED_LABEL] = {**_empty_bucket(), "owner": UNASSIGNED_LABEL, "chats": set()}

    for rec in filtered_rows:
        cid = str(rec.get("chat_id", "")).strip()
        owner = owner_map.get(cid, UNASSIGNED_LABEL) if cid else UNASSIGNED_LABEL
        if owner not in row_buckets:
            row_buckets[owner] = {**_empty_bucket(), "owner": owner, "chats": set()}
        bucket = row_buckets[owner]
        _accumulate_record(bucket, rec, cfg, usd_to_pkr)
        if cid:
            bucket["chats"].add(cid)

    rows_out: List[Dict[str, Any]] = []
    totals = {**_empty_bucket(), "chat_count": 0}

    ordered_keys = [k for k in row_buckets if k != UNASSIGNED_LABEL] + [UNASSIGNED_LABEL]
    for key in ordered_keys:
        b = row_buckets[key]
        chat_cnt = len(b.pop("chats"))
        b["chat_count"] = chat_cnt
        rows_out.append(b)
        for field in (
            "input_tokens",
            "output_tokens",
            "cached_tokens",
            "total_tokens",
            "known_token_calls",
            "unknown_token_calls",
            "known_cost_calls",
            "unknown_cost_calls",
            "calls",
            "chat_count",
        ):
            totals[field] += b[field]
        totals["usd"] += b["usd"]
        totals["pkr"] += b["pkr"]
        totals["has_unknown_cost"] = totals["has_unknown_cost"] or b["has_unknown_cost"]
        totals["has_unknown_tokens"] = totals["has_unknown_tokens"] or b["has_unknown_tokens"]

    available_months = sorted(
        {str(r.get("timestamp", "")).strip()[:7] for r in all_raw if len(str(r.get("timestamp", "")).strip()) >= 7},
        reverse=True,
    )

    return {
        "month": clean_month or "all",
        "available_months": available_months,
        "tracking_started_at": get_tracking_started_at(all_raw),
        "rows": rows_out,
        "totals": totals,
    }


def summarize_staff_assistant_usage(
    *,
    month: Optional[str] = None,
    agent_name: Optional[str] = None,
    records: Optional[List[Dict[str, Any]]] = None,
    agents: Optional[List[Dict[str, Any]]] = None,
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
    now: Optional[datetime] = None,
    log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Summarize ONLY source=='staff_assistant' Gemini calls cleanly without touching customer chats.
    Produces per-agent rows + a 'Super Admin' row whose sum equals assistant totals.
    """
    cfg = pricing if pricing is not None else load_pricing_config()
    all_raw = records if records is not None else load_usage_records(log_path=log_path)
    assist_rows = [r for r in all_raw if str(r.get("source", "")).strip() == STAFF_ASSISTANT_SOURCE]
    all_agents = agent.load_agents() if agents is None else agents

    clean_month = str(month or "").strip()
    if clean_month and clean_month.lower() != "all":
        filtered_rows = [r for r in assist_rows if str(r.get("timestamp", "")).strip().startswith(clean_month)]
    else:
        filtered_rows = list(assist_rows)

    row_buckets: Dict[str, Dict[str, Any]] = {}
    name_lookup: Dict[str, str] = {}
    for ag in all_agents:
        ag_name = str(ag.get("agent_name", "")).strip()
        if ag_name and ag_name not in row_buckets:
            row_buckets[ag_name] = {**_empty_bucket(), "owner": ag_name}
            name_lookup[ag_name.lower()] = ag_name
    row_buckets[SUPER_ADMIN_LABEL] = {**_empty_bucket(), "owner": SUPER_ADMIN_LABEL}
    name_lookup[SUPER_ADMIN_LABEL.lower()] = SUPER_ADMIN_LABEL
    name_lookup["super_admin"] = SUPER_ADMIN_LABEL

    cur_now = now_karachi(now)
    today_prefix = cur_now.strftime("%Y-%m-%d")
    month_prefix = cur_now.strftime("%Y-%m")
    target_agent = str(agent_name or "").strip().lower()
    agent_today = _empty_bucket()
    agent_month = _empty_bucket()

    for rec in filtered_rows:
        raw_staff = str(rec.get("staff_user", "")).strip()
        owner = name_lookup.get(raw_staff.lower(), SUPER_ADMIN_LABEL)
        _accumulate_record(row_buckets[owner], rec, cfg, usd_to_pkr)

        if target_agent and owner.lower() == target_agent:
            ts = str(rec.get("timestamp", "")).strip()
            if ts.startswith(today_prefix):
                _accumulate_record(agent_today, rec, cfg, usd_to_pkr)
            if ts.startswith(month_prefix):
                _accumulate_record(agent_month, rec, cfg, usd_to_pkr)

    ordered_keys = [k for k in row_buckets if k != SUPER_ADMIN_LABEL] + [SUPER_ADMIN_LABEL]
    rows_out: List[Dict[str, Any]] = []
    totals = _empty_bucket()
    for key in ordered_keys:
        b = row_buckets[key]
        rows_out.append(b)
        for field in (
            "input_tokens",
            "output_tokens",
            "cached_tokens",
            "total_tokens",
            "known_token_calls",
            "unknown_token_calls",
            "known_cost_calls",
            "unknown_cost_calls",
            "calls",
        ):
            totals[field] += b[field]
        totals["usd"] += b["usd"]
        totals["pkr"] += b["pkr"]
        totals["has_unknown_cost"] = totals["has_unknown_cost"] or b["has_unknown_cost"]
        totals["has_unknown_tokens"] = totals["has_unknown_tokens"] or b["has_unknown_tokens"]

    agent_bucket = row_buckets.get(name_lookup.get(target_agent, ""), _empty_bucket()) if target_agent else None
    return {
        "month": clean_month or "all",
        "rows": rows_out,
        "totals": totals,
        "agent_bucket": agent_bucket,
        "agent_today": agent_today,
        "agent_this_month": agent_month,
    }


def summarize_combined_usage(
    *,
    month: Optional[str] = None,
    records: Optional[List[Dict[str, Any]]] = None,
    chats: Optional[List[Dict[str, Any]]] = None,
    agents: Optional[List[Dict[str, Any]]] = None,
    prop_area_by_id: Optional[Dict[str, str]] = None,
    pricing: Optional[Dict[str, Any]] = None,
    usd_to_pkr: Optional[float] = None,
    allow_fetch: bool = False,
    log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Combine customer-chat usage (source != 'staff_assistant') and AI Assistant usage
    (source == 'staff_assistant') cleanly with zero double-counting.
    """
    cfg = pricing if pricing is not None else load_pricing_config()
    fx = usd_to_pkr
    if fx is None:
        fx = resolve_usd_to_pkr(allow_fetch=allow_fetch).get("rate")
    all_raw = records if records is not None else load_usage_records(log_path=log_path)
    chat_summary = summarize_super_admin_usage(
        month=month,
        records=all_raw,
        chats=chats,
        agents=agents,
        prop_area_by_id=prop_area_by_id,
        pricing=cfg,
        usd_to_pkr=fx,
    )
    assist_summary = summarize_staff_assistant_usage(
        month=month,
        records=all_raw,
        agents=agents,
        pricing=cfg,
        usd_to_pkr=fx,
    )

    c_tot = chat_summary["totals"]
    a_tot = assist_summary["totals"]
    combined = {**_empty_bucket(), "chat_count": c_tot["chat_count"]}
    for field in (
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "total_tokens",
        "known_token_calls",
        "unknown_token_calls",
        "known_cost_calls",
        "unknown_cost_calls",
        "calls",
    ):
        combined[field] = c_tot[field] + a_tot[field]
    combined["usd"] = c_tot["usd"] + a_tot["usd"]
    combined["pkr"] = c_tot["pkr"] + a_tot["pkr"]
    combined["has_unknown_cost"] = c_tot["has_unknown_cost"] or a_tot["has_unknown_cost"]
    combined["has_unknown_tokens"] = c_tot["has_unknown_tokens"] or a_tot["has_unknown_tokens"]

    return {
        "month": clean_month if (clean_month := str(month or "").strip()) else "all",
        "tracking_started_at": chat_summary["tracking_started_at"],
        "usd_to_pkr": fx,
        "chat_summary": chat_summary,
        "assistant_summary": assist_summary,
        "chat_totals": c_tot,
        "assistant_totals": a_tot,
        "combined_totals": combined,
    }
