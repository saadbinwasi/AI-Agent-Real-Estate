"""
test_deploy_ready.py - Offline readiness checks for Streamlit Community Cloud & Oracle VM deploy.
Zero Gemini, zero Slack, zero network calls; verifies real CSV/log/json files remain unchanged.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Dict, List

import desk_server
import slack_bot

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
    real_chat_dir = BASE_DIR / "chat_logs"
    if real_chat_dir.exists():
        files.extend(sorted(real_chat_dir.glob("*")))
    return {p: _sha256_file(p) for p in files if p.is_file()}


def main() -> int:
    before_hashes = _snapshot_real_files()
    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" ({detail})" if detail else ""))

    # 1. Sensitive & scratch files ignored by git
    ignored_targets = [".env", "state/", "chat_logs/", "dummy.bak", "faq.csv"]
    ignored_ok = True
    missing_ignored: List[str] = []
    for target in ignored_targets:
        proc = subprocess.run(
            ["git", "check-ignore", "-q", target],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            ignored_ok = False
            missing_ignored.append(target)
    check(
        ".gitignore blocks .env, state/, chat_logs/, *.bak, and faq.csv",
        ignored_ok,
        f"missing={missing_ignored}" if missing_ignored else "all ignored",
    )

    # 2. Single dependency lock (uv.lock present, no extra requirements.txt)
    has_uv_lock = (BASE_DIR / "uv.lock").is_file()
    no_req_txt = not (BASE_DIR / "requirements.txt").exists()
    check(
        "uv.lock exists and no extra requirements.txt was added",
        has_uv_lock and no_req_txt,
        f"uv.lock={has_uv_lock}, requirements.txt_absent={no_req_txt}",
    )

    # 3. app.py overrides TZ=Asia/Karachi + time.tzset() without st.secrets copying
    app_src = (BASE_DIR / "app.py").read_text(encoding="utf-8")
    check(
        "app.py overrides TZ='Asia/Karachi' + time.tzset() cleanly",
        'os.environ["TZ"] = "Asia/Karachi"' in app_src
        and "time.tzset()" in app_src
        and "st.secrets" not in app_src,
    )

    # 4. desk_server.py reads DESK_HOST / DESK_PORT with safe defaults
    orig_host = os.environ.pop("DESK_HOST", None)
    orig_port = os.environ.pop("DESK_PORT", None)
    try:
        def_host, def_port = desk_server._get_http_host_port()
        os.environ["DESK_HOST"] = "0.0.0.0"
        os.environ["DESK_PORT"] = "9001"
        env_host, env_port = desk_server._get_http_host_port()
        check(
            "desk_server.py reads DESK_HOST/DESK_PORT with safe local defaults",
            (def_host, def_port) == ("127.0.0.1", 8765)
            and (env_host, env_port) == ("0.0.0.0", 9001),
            f"default={(def_host, def_port)}, override={(env_host, env_port)}",
        )
    finally:
        if orig_host is None:
            os.environ.pop("DESK_HOST", None)
        else:
            os.environ["DESK_HOST"] = orig_host
        if orig_port is None:
            os.environ.pop("DESK_PORT", None)
        else:
            os.environ["DESK_PORT"] = orig_port

    # 5. slack_bot.py reads DESK_SERVER_URL from env with safe local default
    slack_src = (BASE_DIR / "slack_bot.py").read_text(encoding="utf-8")
    check(
        "slack_bot.py reads DESK_SERVER_URL from env with local default",
        'os.getenv("DESK_SERVER_URL", "http://127.0.0.1:8765/mcp")' in slack_src
        and slack_bot.DESK_SERVER_URL.endswith("/mcp"),
        f"default={slack_bot.DESK_SERVER_URL}",
    )

    # 6. Streamlit Cloud single-URL /admin route & hidden sidebar nav
    cfg_src = (BASE_DIR / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    pages_admin = BASE_DIR / "pages" / "admin.py"
    pages_admin_src = pages_admin.read_text(encoding="utf-8") if pages_admin.is_file() else ""
    check(
        ".streamlit/config.toml hides sidebar nav and pages/admin.py delegates to admin.py",
        "showSidebarNavigation = false" in cfg_src
        and pages_admin.is_file()
        and 'os.environ["TZ"] = "Asia/Karachi"' in pages_admin_src
        and "admin.py" in pages_admin_src,
    )

    # 7. app.py includes in-container stdio MCP launcher + sidebar status
    check(
        "app.py includes stdio desk_server.py launcher and sidebar MCP status",
        "_start_stdio_mcp_server" in app_src
        and "desk_server.py" in app_src
        and "Desk Server (MCP):" in app_src
        and "running, started by this app" in app_src,
    )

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
