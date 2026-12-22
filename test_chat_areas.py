"""Offline tests for per-agent area filtering in admin.py and chat_log.py.

Runs exclusively against temporary copies of properties.csv, chat_logs/, and
admin_chats_seen.json by re-pointing path constants. Never calls Gemini or
modifies real data files.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import admin
import agent
import chat_log

BASE_DIR = Path(__file__).resolve().parent

HAMZA_AREAS = "Clifton; DHA Phase 6; DHA Phase 7"
SAAD_AREAS = "Gulshan-e-Iqbal; Gulistan-e-Jauhar"
AYESHA_AREAS = "North Nazimabad; Bahadurabad"


class _AttrSessionState(dict):
    """Minimal dict subclass supporting attribute access like st.session_state."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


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
        BASE_DIR / "admin_chats_seen.json",
    ]
    real_chat_dir = BASE_DIR / "chat_logs"
    if real_chat_dir.exists():
        files.extend(sorted(real_chat_dir.glob("*")))
    return {p: _sha256_file(p) for p in files if p.is_file()}


def _write_temp_properties(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "property_id,area,type,listing,bedrooms,price_pkr,status,listing_url",
                "101,Gulshan-e-Iqbal,flat,rent,2,55000,available,",
                "103,North Nazimabad,portion,rent,3,65000,available,",
                "109,Clifton,flat,rent,3,195000,available,",
                "135,DHA Phase 6,flat,rent,3,220000,available,",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _seed_temp_chats() -> None:
    # 1. Gulshan-e-Iqbal chat (uses save_chat so additive "areas" key is exercised)
    chat_log.save_chat(
        "CH-GUL001",
        "2026-12-20T10:00:00",
        [
            {"role": "user", "content": "Gulshan mein 2 bed flat chahiye"},
            {
                "role": "assistant",
                "content": "Property 101 Gulshan-e-Iqbal mein available hai.",
                "tools": [
                    {
                        "name": "search_properties",
                        "args": {"area": "Gulshan-e-Iqbal"},
                        "state": "ok",
                        "summary": "Found Property 101",
                    }
                ],
            },
        ],
    )

    # 2. Customer searched "dha"
    chat_log.save_chat(
        "CH-DHA001",
        "2026-12-20T10:05:00",
        [
            {"role": "user", "content": "dha mein koi flat dikhao"},
            {
                "role": "assistant",
                "content": "DHA Phase 6 mein options maujood hain.",
                "tools": [
                    {
                        "name": "search_properties",
                        "args": {"area": "dha"},
                        "state": "ok",
                        "summary": "Searched DHA",
                    }
                ],
            },
        ],
    )

    # 3. Chat touching both Clifton (109) and Gulshan-e-Iqbal (101)
    chat_log.save_chat(
        "CH-MIX001",
        "2026-12-20T10:10:00",
        [
            {"role": "user", "content": "Clifton aur Gulshan dono options dekhne hain"},
            {
                "role": "assistant",
                "content": "Property 109 (Clifton) aur Property 101 (Gulshan) available hain.",
                "tools": [
                    {
                        "name": "search_properties",
                        "args": {"area": "Clifton"},
                        "state": "ok",
                        "summary": "Found 109",
                    },
                    {
                        "name": "book_viewing",
                        "args": {"property_id": "101", "customer_name": "Ali"},
                        "state": "ok",
                        "summary": "Booked 101",
                    },
                ],
            },
        ],
    )

    # 4. General chat with no area and no property IDs
    chat_log.save_chat(
        "CH-GEN001",
        "2026-12-20T10:15:00",
        [
            {"role": "user", "content": "Aap ki office timings aur commission kya hai?"},
            {
                "role": "assistant",
                "content": "Office timings 10 AM se 7 PM hain.",
                "tools": [
                    {
                        "name": "search_faq",
                        "args": {"query": "office timings commission"},
                        "state": "info",
                        "summary": "FAQ matched",
                    }
                ],
            },
        ],
    )

    # 5. Old chat JSON file WITHOUT an "areas" key
    old_chat = {
        "chat_id": "CH-OLD001",
        "customer_name": "OldGuest",
        "started_at": "2026-12-19 09:00:00",
        "last_activity": "2026-12-19 09:05:00",
        "message_count": 2,
        "properties": ["101"],
        "actions": [],
        "had_error": False,
        "messages": [
            {"role": "user", "content": "Property 101 dekhni hai", "time": "2026-12-19 09:00:00", "error": False, "tools": []},
            {"role": "assistant", "content": "Property 101 available hai.", "time": "2026-12-19 09:05:00", "error": False, "tools": []},
        ],
    }
    (chat_log.CHAT_DIR / "CH-OLD001.json").write_text(
        json.dumps(old_chat, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main() -> int:
    before_hashes = _snapshot_real_files()
    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_chat_areas_"))

    orig_props_csv = agent.PROPERTIES_CSV
    orig_chat_dir = chat_log.CHAT_DIR
    orig_chat_seen = admin.CHAT_SEEN_FILE
    orig_session_state = admin.st.session_state

    results: List[tuple[str, bool, str]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        results.append((name, bool(passed), detail))
        tag = "PASS" if passed else "FAIL"
        suffix = f" ({detail})" if detail else ""
        print(f"[{tag}] {name}{suffix}")

    try:
        temp_props = tmp_dir / "properties.csv"
        temp_chats = tmp_dir / "chat_logs"
        temp_chats.mkdir(parents=True, exist_ok=True)
        temp_seen = tmp_dir / "admin_chats_seen.json"

        _write_temp_properties(temp_props)

        agent.PROPERTIES_CSV = temp_props
        chat_log.CHAT_DIR = temp_chats
        admin.CHAT_SEEN_FILE = temp_seen
        admin.st.session_state = _AttrSessionState()

        _seed_temp_chats()

        hamza_ids = {c["chat_id"] for c in admin.load_visible_chats(HAMZA_AREAS)}
        saad_ids = {c["chat_id"] for c in admin.load_visible_chats(SAAD_AREAS)}
        ayesha_ids = {c["chat_id"] for c in admin.load_visible_chats(AYESHA_AREAS)}

        check(
            "Gulshan chat visible to Saad only (not Hamza or Ayesha)",
            ("CH-GUL001" in saad_ids)
            and ("CH-GUL001" not in hamza_ids)
            and ("CH-GUL001" not in ayesha_ids),
            f"saad={sorted(saad_ids)}, hamza={sorted(hamza_ids)}, ayesha={sorted(ayesha_ids)}",
        )

        check(
            "'dha' search chat visible to Hamza only",
            ("CH-DHA001" in hamza_ids)
            and ("CH-DHA001" not in saad_ids)
            and ("CH-DHA001" not in ayesha_ids),
            f"hamza={sorted(hamza_ids)}, saad={sorted(saad_ids)}, ayesha={sorted(ayesha_ids)}",
        )

        check(
            "Clifton + Gulshan chat visible to Hamza and Saad (not Ayesha)",
            ("CH-MIX001" in hamza_ids)
            and ("CH-MIX001" in saad_ids)
            and ("CH-MIX001" not in ayesha_ids),
            f"hamza={sorted(hamza_ids)}, saad={sorted(saad_ids)}, ayesha={sorted(ayesha_ids)}",
        )

        gen_chat = next(c for c in chat_log.load_chats() if c["chat_id"] == "CH-GEN001")
        gen_card_html = admin.render_chat_card(
            gen_chat,
            "new",
            False,
            is_general=(len(chat_log.chat_areas(gen_chat)) == 0),
        )
        check(
            "No-area chat visible to all 3 agents and tagged General",
            ("CH-GEN001" in hamza_ids)
            and ("CH-GEN001" in saad_ids)
            and ("CH-GEN001" in ayesha_ids)
            and ("General" in gen_card_html),
            f"has_general_tag={'General' in gen_card_html}",
        )

        hamza_seen = admin.load_chat_seen("Hamza")
        hamza_unread = sum(
            1
            for c in admin.load_visible_chats(HAMZA_AREAS)
            if admin.chat_state(c, hamza_seen) != "read"
        )
        check(
            "Hamza unread count excludes Gulshan chats",
            hamza_unread == 3,
            f"hamza_unread={hamza_unread} (expected 3: CH-DHA001, CH-MIX001, CH-GEN001)",
        )

        old_raw = json.loads((temp_chats / "CH-OLD001.json").read_text(encoding="utf-8"))
        all_loaded = chat_log.load_chats()
        old_loaded = next((c for c in all_loaded if c["chat_id"] == "CH-OLD001"), None)
        old_areas = chat_log.chat_areas(old_loaded) if old_loaded else []
        check(
            "Old chat file without 'areas' key loads and resolves area",
            ("areas" not in old_raw)
            and (old_loaded is not None)
            and (old_areas == ["Gulshan-e-Iqbal"])
            and ("CH-OLD001" in saad_ids)
            and ("CH-OLD001" not in hamza_ids),
            f"old_areas={old_areas}",
        )

        # Even if session state somehow had CH-GUL001, open_chat rejects it for Hamza.
        admin.st.session_state.sel_chat = "CH-GUL001"
        admin.open_chat("Hamza", "CH-GUL001", HAMZA_AREAS)
        blocked_sel = admin.st.session_state.get("sel_chat")
        seen_after_blocked = admin.load_chat_seen("Hamza")

        # Allowed chat can be selected via open_chat and appears in visible by_id map.
        admin.open_chat("Hamza", "CH-DHA001", HAMZA_AREAS)
        allowed_sel = admin.st.session_state.get("sel_chat")
        hamza_by_id = {c["chat_id"]: c for c in admin.load_visible_chats(HAMZA_AREAS)}

        check(
            "Out-of-area chat cannot be opened or marked seen by id",
            (blocked_sel is None)
            and ("CH-GUL001" not in seen_after_blocked)
            and ("CH-GUL001" not in hamza_by_id)
            and (allowed_sel == "CH-DHA001")
            and ("CH-DHA001" in hamza_by_id),
            f"blocked_sel={blocked_sel}, allowed_sel={allowed_sel}",
        )

    finally:
        agent.PROPERTIES_CSV = orig_props_csv
        chat_log.CHAT_DIR = orig_chat_dir
        admin.CHAT_SEEN_FILE = orig_chat_seen
        admin.st.session_state = orig_session_state
        shutil.rmtree(tmp_dir, ignore_errors=True)

    after_hashes = _snapshot_real_files()
    hashes_ok = before_hashes == after_hashes
    check(
        "Real CSVs and chat_logs files unchanged by SHA-256",
        hashes_ok,
        f"verified {len(before_hashes)} files",
    )

    passed_count = sum(1 for _, ok, _ in results if ok)
    total_count = len(results)
    print(f"Summary: {passed_count}/{total_count} passed")
    return 0 if passed_count == total_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
