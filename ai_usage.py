"""
ai_usage.py - Fail-safe Gemini token & cost tracking and single-owner area attribution.

Stores append-only metadata records (no prompt/message text or PII) under a thread + file
lock in Asia/Karachi time. Never breaks live chats, Slack, follow-ups, or RAG on error.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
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

TIMEZONE = "Asia/Karachi"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
UNASSIGNED_LABEL = "Unassigned / Shared"

_log_lock = threading.RLock()

_usage_ctx: contextvars.ContextVar[Tuple[str, str]] = contextvars.ContextVar(
    "ai_usage_ctx",
    default=("", ""),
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
        return _usage_ctx.get()
    except Exception:
        return ("", "")


def enter_usage_context(source: str = "", chat_id: str = "") -> contextvars.Token:
    """Bind (source, chat_id) context and return reset token for try/finally blocks."""
    prev_source, prev_chat_id = get_usage_context()
    new_source = str(source or prev_source or "").strip()
    new_chat_id = str(chat_id if chat_id != "" else prev_chat_id).strip()
    return _usage_ctx.set((new_source, new_chat_id))


def exit_usage_context(token: Optional[contextvars.Token]) -> None:
    """Restore previous (source, chat_id) context safely."""
    if token is None:
        return
    try:
        _usage_ctx.reset(token)
    except Exception:
        pass


@contextmanager
def usage_context(source: str = "", chat_id: str = "") -> Iterator[None]:
    """Temporarily bind (source, chat_id) metadata for nested Gemini / RAG calls."""
    token = enter_usage_context(source=source, chat_id=chat_id)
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
        clean_source = _sanitize_short_id(source or ctx_source or ("rag_embed" if is_embedding else "unknown"), max_len=40)
        clean_chat_id = _sanitize_short_id(chat_id if chat_id != "" else ctx_chat_id, max_len=64)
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
    """Aggregate usage & estimated cost per non-empty chat_id."""
    cfg = pricing if pricing is not None else load_pricing_config()
    rows = records if records is not None else load_usage_records(log_path=log_path)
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
    rows = records if records is not None else load_usage_records(log_path=log_path)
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
        },
        "top_chats": top_chats,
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
    all_rows = records if records is not None else load_usage_records(log_path=log_path)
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
        {str(r.get("timestamp", "")).strip()[:7] for r in all_rows if len(str(r.get("timestamp", "")).strip()) >= 7},
        reverse=True,
    )

    return {
        "month": clean_month or "all",
        "available_months": available_months,
        "tracking_started_at": get_tracking_started_at(all_rows),
        "rows": rows_out,
        "totals": totals,
    }
