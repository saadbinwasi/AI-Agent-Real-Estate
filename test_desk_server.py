"""
test_desk_server.py - Isolated verification suite for Desk Server (desk_server.py).

Runs all data-touching checks on temporary copies of the CSV/log files by
re-pointing all path constants in agent.py, and verifies via SHA-256 hashes
that the real data files are completely untouched before and after.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uvicorn
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

import agent
import desk_server
import rag_hybrid

BASE_DIR = Path(__file__).resolve().parent

EXPECTED_CUSTOMER_TOOLS = {
    "desk_search_properties",
    "desk_find_free_slots",
    "desk_book_viewing",
    "desk_find_my_bookings",
    "desk_cancel_viewing",
    "desk_reschedule_viewing",
    "desk_search_faq",
}

EXPECTED_STAFF_TOOLS = EXPECTED_CUSTOMER_TOOLS | {
    "desk_set_property_status",
    "desk_staff_overview",
}

PROTECTED_DATA_FILES = [
    p
    for p in (
        BASE_DIR / "properties.csv",
        BASE_DIR / "agents.csv",
        BASE_DIR / "agent_slots.csv",
        BASE_DIR / "viewings.csv",
        BASE_DIR / "viewings_log.csv",
        BASE_DIR / "viewings_old.csv",
        BASE_DIR / "staff_alerts.log",
        BASE_DIR / "tool_tests.csv",
    )
    if p.exists()
]


def compute_sha256(filepath: Path) -> str:
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _extract_result_dict(result: Any) -> Dict[str, Any]:
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        inner = sc.get("result")
        if isinstance(inner, dict):
            return inner
        return dict(sc)
    text = _extract_result_text(result)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return {"status": "error" if getattr(result, "is_error", False) else "ok", "message": text}


def _extract_result_text(result: Any) -> str:
    parts: List[str] = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    if parts:
        return "\n".join(parts)
    if getattr(result, "structured_content", None) is not None:
        return json.dumps(result.structured_content)
    return str(result)


def _slot_label_to_24h(label: str) -> Optional[str]:
    """Convert '10:00 AM - 11:00 AM' (or '4:00 PM - 5:00 PM') to 'HH:MM'."""
    start_part = label.split("-")[0].strip()
    match = re.match(r"^(\d{1,2}):(\d{2})\s*(AM|PM)$", start_part, re.IGNORECASE)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    ampm = match.group(3).upper()
    if ampm == "AM" and hour == 12:
        hour = 0
    elif ampm == "PM" and hour != 12:
        hour += 12
    return f"{hour:02d}:{minute:02d}"


class _InProcessHttpServer:
    """Runs the customer HTTP door in a background thread using patched agent paths."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.port = _find_free_port()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        mcp_srv = desk_server.create_server(include_staff_tools=False)
        app = desk_server._build_http_app(mcp_srv, token=token)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self.port,
            log_level="critical",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> "_InProcessHttpServer":
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if self._server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("Timed out starting in-process HTTP Desk Server.")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


def _setup_temp_agent_paths(temp_dir: Path) -> Dict[str, Any]:
    """Copy real data files into temp_dir and re-point all path constants in agent.py."""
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


async def _find_bookable_property_and_slot(
    session: ClientSession,
) -> Tuple[str, str, str, str, str]:
    """Find two available properties and two future free slots in temp data."""
    search_res = _extract_result_dict(
        await session.call_tool("desk_search_properties", {})
    )
    available_props = [
        str(p["property_id"]).strip()
        for p in search_res.get("properties", [])
        if str(p.get("status", "")).strip().lower() == "available"
    ]
    if len(available_props) < 2:
        raise RuntimeError("Need at least 2 available properties in temp properties.csv.")

    primary_pid = available_props[0]
    other_pid = available_props[1]

    found_times: List[Tuple[str, str]] = []
    today = datetime.now().date()
    for offset in range(1, 14):
        date_str = (today + timedelta(days=offset)).strftime("%Y-%m-%d")
        slots_res = _extract_result_dict(
            await session.call_tool(
                "desk_find_free_slots",
                {"property_id": primary_pid, "date": date_str},
            )
        )
        for label in slots_res.get("slots", []):
            hhmm = _slot_label_to_24h(label)
            if hhmm:
                found_times.append((date_str, hhmm))
            if len(found_times) >= 2:
                break
        if len(found_times) >= 2:
            break

    if len(found_times) < 2:
        raise RuntimeError(f"Could not find 2 free future slots for property {primary_pid}.")

    return (
        primary_pid,
        other_pid,
        f"{found_times[0][0]} {found_times[0][1]}",
        f"{found_times[1][0]} {found_times[1][1]}",
        found_times[0][0],
    )


def _flatten_exception_text(exc: BaseException) -> str:
    """Recursively collect messages from nested ExceptionGroups."""
    parts = [f"{type(exc).__name__}: {exc}"]
    for sub in getattr(exc, "exceptions", ()) or ():
        parts.append(_flatten_exception_text(sub))
    return " | ".join(parts)


async def _run_http_checks(url: str, valid_token: str, results: List[Tuple[str, bool, str]]) -> None:
    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))

    headers = {"Authorization": f"Bearer {valid_token}"}
    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(url, http_client=http_client) as streams:
            read_stream, write_stream = streams[0], streams[1]
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # Check 1: HTTP menu is exactly 7 tools
                tools_resp = await session.list_tools()
                http_names = {t.name for t in tools_resp.tools}
                record(
                    "HTTP menu is exactly 7 tools",
                    len(tools_resp.tools) == 7 and http_names == EXPECTED_CUSTOMER_TOOLS,
                    f"got {sorted(http_names)}",
                )

                # FAQ checks over HTTP (with RAG_NO_EMBEDDINGS=1 -> offline keyword search)
                faq_hit = _extract_result_dict(
                    await session.call_tool("desk_search_faq", {"query": "commission kitna hai"})
                )
                record(
                    "desk_search_faq hit returns status success",
                    faq_hit.get("status") == "success",
                    f"status={faq_hit.get('status')}, count={faq_hit.get('count')}",
                )

                faq_miss = _extract_result_dict(
                    await session.call_tool("desk_search_faq", {"query": "swimming pool wala ghar"})
                )
                record(
                    "desk_search_faq miss returns status no_match",
                    faq_miss.get("status") == "no_match",
                    f"status={faq_miss.get('status')}",
                )

                # Check 3: Staff tool over HTTP -> Unknown tool
                unknown_text = ""
                try:
                    res = await session.call_tool(
                        "desk_set_property_status",
                        {"property_id": "101", "status": "booked"},
                    )
                    unknown_text = _extract_result_text(res)
                except Exception as exc:
                    unknown_text = str(exc)
                record(
                    "Staff tool over HTTP -> Unknown tool",
                    "unknown tool" in unknown_text.lower(),
                    f"got '{unknown_text}'",
                )

                # Prepare temp properties/slots for Checks 6 & 7
                primary_pid, other_pid, slot_1, slot_2, _ = await _find_bookable_property_and_slot(session)

                # Check 6: Same error for wrong name vs wrong/missing booking ID (on temp data)
                setup_res = _extract_result_dict(
                    await session.call_tool(
                        "desk_book_viewing",
                        {
                            "customer_name": "Ayesha Khan",
                            "property_id": primary_pid,
                            "viewing_time": slot_1,
                        },
                    )
                )
                setup_bid = str(setup_res.get("booking_id", "")).strip()
                if setup_res.get("status") != "success" or not setup_bid.startswith("PT-"):
                    record(
                        "Same error for wrong name vs no booking",
                        False,
                        f"setup booking failed: {setup_res}",
                    )
                else:
                    wrong_name_cancel = _extract_result_dict(
                        await session.call_tool(
                            "desk_cancel_viewing",
                            {"customer_name": "Wrong Customer", "booking_id": setup_bid},
                        )
                    )
                    no_booking_cancel = _extract_result_dict(
                        await session.call_tool(
                            "desk_cancel_viewing",
                            {"customer_name": "Ayesha Khan", "booking_id": "PT-ZZZZ99"},
                        )
                    )
                    wrong_name_resched = _extract_result_dict(
                        await session.call_tool(
                            "desk_reschedule_viewing",
                            {
                                "customer_name": "Wrong Customer",
                                "booking_id": setup_bid,
                                "new_time": slot_2,
                            },
                        )
                    )
                    no_booking_resched = _extract_result_dict(
                        await session.call_tool(
                            "desk_reschedule_viewing",
                            {
                                "customer_name": "Ayesha Khan",
                                "booking_id": "PT-ZZZZ99",
                                "new_time": slot_2,
                            },
                        )
                    )
                    expected_err = (
                        "No future booked viewing found for that name and booking ID. "
                        "Please confirm your full name and booking ID."
                    )
                    cancel_same = (
                        wrong_name_cancel.get("status") == "error"
                        and wrong_name_cancel.get("message") == expected_err
                        and no_booking_cancel.get("message") == expected_err
                    )
                    resched_same = (
                        wrong_name_resched.get("status") == "error"
                        and wrong_name_resched.get("message") == expected_err
                        and no_booking_resched.get("message") == expected_err
                    )
                    record(
                        "Same error for wrong name vs no booking",
                        cancel_same and resched_same,
                        f"cancel_msg='{wrong_name_cancel.get('message')}'",
                    )

                # Check 7: book -> find_my_bookings -> cancel round trip using booking_id (on temp data)
                book_res = _extract_result_dict(
                    await session.call_tool(
                        "desk_book_viewing",
                        {
                            "customer_name": "Zainab Tariq",
                            "property_id": other_pid,
                            "viewing_time": slot_2,
                        },
                    )
                )
                booking_id = str(book_res.get("booking_id", "")).strip()
                found_before = _extract_result_dict(
                    await session.call_tool(
                        "desk_find_my_bookings",
                        {"customer_name": "Zainab Tariq"},
                    )
                )
                cancel_res = _extract_result_dict(
                    await session.call_tool(
                        "desk_cancel_viewing",
                        {"customer_name": "Zainab Tariq", "booking_id": booking_id},
                    )
                )
                found_after = _extract_result_dict(
                    await session.call_tool(
                        "desk_find_my_bookings",
                        {"customer_name": "Zainab Tariq"},
                    )
                )
                before_pids = [
                    str(b.get("property_id", "")).strip()
                    for b in found_before.get("bookings", [])
                ]
                id_hidden_in_lookup = booking_id not in json.dumps(found_before)
                round_trip_ok = (
                    book_res.get("status") == "success"
                    and booking_id.startswith("PT-")
                    and len(booking_id) == 9
                    and found_before.get("status") == "success"
                    and found_before.get("count") == 1
                    and other_pid in before_pids
                    and id_hidden_in_lookup
                    and cancel_res.get("status") == "success"
                    and found_after.get("status") == "success"
                    and found_after.get("count") == 0
                )
                record(
                    "book -> find_my_bookings -> cancel round trip",
                    round_trip_ok,
                    f"booking_id={booking_id}, book={book_res.get('status')}, before_count={found_before.get('count')}, id_hidden={id_hidden_in_lookup}, cancel={cancel_res.get('status')}, after_count={found_after.get('count')}",
                )

    # Check 4: Wrong token refused (verify HTTP 401 and MCP client refusal)
    wrong_headers = {"Authorization": "Bearer wrong-token-" + ("x" * 40)}
    wrong_refused = False
    wrong_detail = "unexpectedly succeeded"
    async with create_mcp_http_client(headers=wrong_headers) as bad_client:
        http_resp = await bad_client.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        got_401 = http_resp.status_code == 401
        mcp_rejected = False
        try:
            async with streamable_http_client(url, http_client=bad_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as bad_session:
                    await bad_session.initialize()
        except BaseException as exc:
            err_text = _flatten_exception_text(exc)
            if "ConnectError" not in err_text:
                mcp_rejected = True
        wrong_refused = got_401 and mcp_rejected
        wrong_detail = f"http_status={http_resp.status_code}, mcp_rejected={mcp_rejected}"
    record("Wrong token refused", wrong_refused, wrong_detail)


async def _check_staff_stdio_menu(admin_key: str) -> Tuple[bool, str]:
    env = os.environ.copy()
    env["DESK_ADMIN_KEY"] = admin_key
    env["RAG_NO_EMBEDDINGS"] = "1"
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["desk_server.py", "--role", "staff", "--admin-key", admin_key],
        env=env,
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools_resp = await session.list_tools()
            staff_names = {t.name for t in tools_resp.tools}
            ok = len(tools_resp.tools) == 9 and staff_names == EXPECTED_STAFF_TOOLS
            return ok, f"got {sorted(staff_names)}"


def main() -> int:
    os.environ["RAG_NO_EMBEDDINGS"] = "1"
    orig_embedder = rag_hybrid.EMBEDDER

    def _disabled_embedder(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Embeddings disabled (RAG_NO_EMBEDDINGS=1)")

    rag_hybrid.EMBEDDER = _disabled_embedder

    initial_hashes = {p: compute_sha256(p) for p in PROTECTED_DATA_FILES}
    results: List[Tuple[str, bool, str]] = []

    temp_dir = Path(tempfile.mkdtemp(prefix="desk_server_test_"))
    originals = _setup_temp_agent_paths(temp_dir)

    test_token = "test-bearer-token-0123456789abcdef0123456789abcdef"
    test_admin_key = "test-admin-key-0123456789abcdef"

    try:
        # Check 2: Staff menu is exactly 9 (real stdio door, list_tools only -> no CSV access)
        staff_ok, staff_detail = asyncio.run(_check_staff_stdio_menu(test_admin_key))
        results.append(("Staff menu is exactly 9", staff_ok, staff_detail))

        # Check 5: Wrong admin key refuses to start
        bad_env = os.environ.copy()
        bad_env["DESK_ADMIN_KEY"] = test_admin_key
        bad_env["RAG_NO_EMBEDDINGS"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                str(BASE_DIR / "desk_server.py"),
                "--role",
                "staff",
                "--admin-key",
                "wrong-admin-key",
            ],
            capture_output=True,
            text=True,
            env=bad_env,
        )
        results.append(
            (
                "Wrong admin key refuses to start",
                proc.returncode != 0,
                f"exit_code={proc.returncode}, stderr='{proc.stderr.strip()}'",
            )
        )

        # Checks 1, 3, 4, 6, 7, and FAQ checks over HTTP against temp copies
        with _InProcessHttpServer(token=test_token) as srv:
            asyncio.run(_run_http_checks(srv.url, test_token, results))
    finally:
        rag_hybrid.EMBEDDER = orig_embedder
        _restore_agent_paths(originals)
        shutil.rmtree(temp_dir, ignore_errors=True)

    # Check 8: Real data files unchanged by SHA-256 before and after
    final_hashes = {p: compute_sha256(p) for p in PROTECTED_DATA_FILES}
    changed = [p.name for p in PROTECTED_DATA_FILES if initial_hashes[p] != final_hashes[p]]
    results.append(
        (
            "Real data files unchanged (SHA-256)",
            len(changed) == 0,
            f"checked {len(PROTECTED_DATA_FILES)} files; changed={changed}",
        )
    )

    # Re-order results cleanly for display
    print("\n=== Desk Server Test Results ===")
    all_passed = True
    for name, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        if not ok:
            all_passed = False
        print(f"[{tag}] {name}: {detail}")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
