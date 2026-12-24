"""
durable.py - Pure-stdlib atomic durability primitives (state, run_once, claims, crash switch).

All state files live under DURABLE_STATE_DIR (defaults to ./state/) so tests can
isolate runs in a temporary directory without touching real project state.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent
_DEFAULT_STATE_DIR = BASE_DIR / "state"

_lock = threading.RLock()


def state_dir() -> Path:
    """Resolve the active state directory dynamically from DURABLE_STATE_DIR."""
    override = os.getenv("DURABLE_STATE_DIR", "").strip()
    return Path(override) if override else _DEFAULT_STATE_DIR


def _bucket_path(name: str) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "default")).strip("._") or "default"
    return state_dir() / f"{safe_name}.json"


def _read_bucket_unlocked(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_bucket_unlocked(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def save_state(name: str, key: str, value: Any) -> None:
    """Atomically store value under bucket `name` and `key`."""
    path = _bucket_path(name)
    with _lock:
        data = _read_bucket_unlocked(path)
        data[str(key)] = value
        _write_bucket_unlocked(path, data)


def load_state(name: str, key: Optional[str] = None) -> Any:
    """Load either the full bucket dict (key=None) or a single entry (or None)."""
    path = _bucket_path(name)
    with _lock:
        data = _read_bucket_unlocked(path)
        if key is None:
            return dict(data)
        return data.get(str(key))


def clear_state(name: str, key: Optional[str] = None) -> None:
    """Delete either a single key from bucket `name` or the entire bucket file."""
    path = _bucket_path(name)
    with _lock:
        if key is None:
            if path.exists():
                path.unlink(missing_ok=True)
            return
        data = _read_bucket_unlocked(path)
        if str(key) in data:
            del data[str(key)]
            _write_bucket_unlocked(path, data)


def _prune_expired_unlocked(data: Dict[str, Any], now: float) -> bool:
    """Remove any dict entry whose numeric 'expires_at' is <= now."""
    expired_keys = [
        k
        for k, v in data.items()
        if isinstance(v, dict)
        and v.get("expires_at") is not None
        and float(v["expires_at"]) <= now
    ]
    for k in expired_keys:
        del data[k]
    return bool(expired_keys)


def run_once(
    key: str,
    fn: Callable[[], Dict[str, Any]],
    ttl_seconds: float,
    bucket: str = "run_once",
) -> Dict[str, Any]:
    """
    Execute fn() only if `key` is not already DONE (and unexpired).
    Persists result ONLY when result.get('status') == 'success'.
    Repeated calls within ttl_seconds return the stored result without calling fn().
    """
    clean_key = str(key)
    path = _bucket_path(bucket)
    with _lock:
        now = time.time()
        data = _read_bucket_unlocked(path)
        pruned = _prune_expired_unlocked(data, now)

        existing = data.get(clean_key)
        if isinstance(existing, dict) and existing.get("status") == "done" and "result" in existing:
            if pruned:
                _write_bucket_unlocked(path, data)
            stored = existing["result"]
            return dict(stored) if isinstance(stored, dict) else stored

        if pruned:
            _write_bucket_unlocked(path, data)

        result = fn()

        if isinstance(result, dict) and result.get("status") == "success":
            now_after = time.time()
            data = _read_bucket_unlocked(path)
            _prune_expired_unlocked(data, now_after)
            data[clean_key] = {
                "status": "done",
                "created_at": now_after,
                "expires_at": now_after + float(ttl_seconds),
                "result": result,
            }
            _write_bucket_unlocked(path, data)

        return result


def claim_key(name: str, key: str, ttl_seconds: Optional[float] = None) -> bool:
    """
    Atomically claim `key` in bucket `name`.
    Returns True if newly claimed, False if already claimed (and unexpired).
    """
    clean_key = str(key)
    path = _bucket_path(name)
    with _lock:
        now = time.time()
        data = _read_bucket_unlocked(path)
        pruned = _prune_expired_unlocked(data, now)
        if clean_key in data:
            if pruned:
                _write_bucket_unlocked(path, data)
            return False
        entry: Dict[str, Any] = {"claimed_at": now}
        if ttl_seconds is not None:
            entry["expires_at"] = now + float(ttl_seconds)
        data[clean_key] = entry
        _write_bucket_unlocked(path, data)
        return True


def is_claimed(name: str, key: str) -> bool:
    """Return True if `key` is currently claimed (unexpired) in bucket `name`."""
    clean_key = str(key)
    path = _bucket_path(name)
    with _lock:
        now = time.time()
        data = _read_bucket_unlocked(path)
        if _prune_expired_unlocked(data, now):
            _write_bucket_unlocked(path, data)
        return clean_key in data


def maybe_crash(point: str) -> None:
    """Test-only crash switch triggered via DURABLE_CRASH_AT (after_claim | after_send)."""
    target = os.getenv("DURABLE_CRASH_AT", "").strip()
    if target and target == str(point):
        raise SystemExit(3)


_UNSET = object()


def save_web_session(
    chat_id: str,
    guard_user_id: str,
    chat_started_at: str,
    delivered_followups: Optional[list[str]] = None,
    pending_checkpoint: Any = _UNSET,
) -> None:
    """Persist active Streamlit chat metadata and confirmation checkpoint in state/web_sessions.json."""
    clean_cid = str(chat_id or "").strip()
    if not clean_cid:
        return
    if pending_checkpoint is _UNSET:
        existing = load_state("web_sessions", clean_cid)
        cp_val = existing.get("pending_checkpoint") if isinstance(existing, dict) else None
    else:
        cp_val = pending_checkpoint
    save_state(
        "web_sessions",
        clean_cid,
        {
            "guard_user_id": str(guard_user_id or ""),
            "chat_started_at": str(chat_started_at or ""),
            "delivered_followups": sorted(set(str(x) for x in (delivered_followups or []))),
            "pending_checkpoint": cp_val if isinstance(cp_val, dict) else None,
            "updated_at": time.time(),
        },
    )


def load_web_session(chat_id: str) -> Optional[Dict[str, Any]]:
    """Load persisted Streamlit web session metadata by chat_id."""
    clean_cid = str(chat_id or "").strip()
    if not clean_cid:
        return None
    val = load_state("web_sessions", clean_cid)
    return dict(val) if isinstance(val, dict) else None


def save_web_checkpoint(chat_id: str, checkpoint: Optional[Dict[str, Any]]) -> None:
    """Update only pending_checkpoint on an existing or minimal web session record."""
    clean_cid = str(chat_id or "").strip()
    if not clean_cid:
        return
    existing = load_web_session(clean_cid) or {}
    save_web_session(
        clean_cid,
        str(existing.get("guard_user_id", "")),
        str(existing.get("chat_started_at", "")),
        existing.get("delivered_followups") or [],
        pending_checkpoint=checkpoint,
    )


def load_web_checkpoint(chat_id: str) -> Optional[Dict[str, Any]]:
    """Load saved pending_checkpoint dict for a Streamlit chat, if present."""
    sess = load_web_session(chat_id)
    if not isinstance(sess, dict):
        return None
    cp = sess.get("pending_checkpoint")
    return dict(cp) if isinstance(cp, dict) else None
