"""
desk_server.py - MCP server ("Desk Server") for Prime Time Properties.

Two doors, two keys:
1. Staff door (stdio):
   python desk_server.py --role staff --admin-key <key>
   Requires DESK_ADMIN_KEY in .env (checked with hmac.compare_digest).
   Exposes all 8 tools (6 customer tools + 2 staff-only tools).

2. Customer door (Streamable HTTP):
   python desk_server.py --http
   Listens on http://127.0.0.1:8765/mcp.
   Requires DESK_SERVER_TOKEN in .env (at least 32 characters) and
   "Authorization: Bearer <DESK_SERVER_TOKEN>" on every HTTP request.
   Exposes ONLY the 6 customer tools.
"""

from __future__ import annotations

import argparse
import functools
import hmac
import inspect
import os
import re
import sys
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Literal, Optional

from dotenv import load_dotenv
from starlette.responses import JSONResponse
import uvicorn

try:
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:
    from mcp.server.mcpserver import MCPServer as FastMCP

from agent import (
    book_viewing,
    cancel_viewing,
    find_free_slots,
    find_my_bookings,
    format_viewing_time,
    load_properties,
    load_slots,
    make_property_name,
    notify_staff,
    reschedule_viewing,
    save_properties,
    search_properties,
)
from brain import (
    BOOK_VIEWING_CONTRACT,
    CANCEL_VIEWING_CONTRACT,
    FIND_FREE_SLOTS_CONTRACT,
    FIND_MY_BOOKINGS_CONTRACT,
    RESCHEDULE_VIEWING_CONTRACT,
    SEARCH_PROPERTIES_CONTRACT,
)
import guards
from brain import SEARCH_FAQ_CONTRACT
from rag_hybrid import search_faq

DESK_SEARCH_FAQ_CONTRACT = SEARCH_FAQ_CONTRACT.replace("search_faq", "desk_search_faq")


# Single lock serializing all CSV / log write tools inside this process.
_write_lock = threading.Lock()
_write_cap_lock = threading.Lock()
_WRITE_CAP_PER_MINUTE = 30
_WRITE_CAP_WINDOW_SECONDS = 60.0
_write_timestamps: Deque[float] = deque()
_MAX_ARG_CHARS = 80

# Tool names from brain.py that receive the "desk_" prefix in contract text.
_CUSTOMER_TOOL_NAMES = (
    "search_properties",
    "book_viewing",
    "find_free_slots",
    "cancel_viewing",
    "reschedule_viewing",
    "find_my_bookings",
)
_TOOL_NAME_PATTERN = re.compile(
    r"\b(" + "|".join(_CUSTOMER_TOOL_NAMES) + r")\b"
)


def _prefix_contract(contract: str) -> str:
    """Reuse a contract string from brain.py with 'desk_' prefixed tool names."""
    return _TOOL_NAME_PATTERN.sub(r"desk_\1", contract)


DESK_SEARCH_PROPERTIES_CONTRACT = _prefix_contract(SEARCH_PROPERTIES_CONTRACT)
DESK_BOOK_VIEWING_CONTRACT = _prefix_contract(BOOK_VIEWING_CONTRACT)
DESK_FIND_FREE_SLOTS_CONTRACT = _prefix_contract(FIND_FREE_SLOTS_CONTRACT)
DESK_CANCEL_VIEWING_CONTRACT = _prefix_contract(CANCEL_VIEWING_CONTRACT)
DESK_RESCHEDULE_VIEWING_CONTRACT = _prefix_contract(RESCHEDULE_VIEWING_CONTRACT)
DESK_FIND_MY_BOOKINGS_CONTRACT = _prefix_contract(FIND_MY_BOOKINGS_CONTRACT)

DESK_SET_PROPERTY_STATUS_CONTRACT = """\
WHAT: Updates a property's status in properties.csv to 'available' or
  'booked' and logs a staff alert to staff_alerts.log.
USE WHEN: Staff needs to mark a property as booked (for example after a
  deal closes) or reopen a property as available.
DO NOT USE: Do not use for customer viewing appointments (use
  desk_book_viewing or desk_cancel_viewing), and do not use to change
  prices or delete properties.
INPUT: property_id (required string), status (required string, must be
  'available' or 'booked').
RETURNS: Dictionary with status ('success' or 'error') and a message
  explaining what happened or what to do next."""

DESK_STAFF_OVERVIEW_CONTRACT = """\
WHAT: Reads agent_slots.csv and properties.csv and returns upcoming booked
  viewings with customer name, property details, agent name, date, and
  time (read-only, changes nothing).
USE WHEN: Staff asks for an overview of upcoming scheduled viewings,
  optionally filtered to a specific date.
DO NOT USE: Do not use to book, cancel, or reschedule viewings, and never
  expose this output to customers.
INPUT: date (optional string, 'YYYY-MM-DD' to filter to a single day; omit
  to list all upcoming booked viewings).
RETURNS: Dictionary with status ('success' or 'error'), count, bookings
  list (customer_name, property_id, property_name, agent_name, date,
  viewing_time), and a message."""


def _internal_error(action: str) -> Dict[str, Any]:
    """Return a safe, guiding error dictionary without stack traces or internals."""
    return {
        "status": "error",
        "message": (
            f"An unexpected error occurred while {action}. "
            "Please double-check your inputs and try again, or contact Prime Time Properties staff if the issue persists."
        ),
    }


def _filter_result_strings(obj: Any) -> Any:
    """Recursively pass non-empty string fields in tool results through guards.filter_output."""
    if isinstance(obj, str):
        return guards.filter_output(obj) if obj and obj.strip() else obj
    if isinstance(obj, list):
        return [_filter_result_strings(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _filter_result_strings(v) for k, v in obj.items()}
    return obj


def _validate_text_args(**fields: Any) -> Optional[Dict[str, Any]]:
    """Validate free-text MCP args: max 80 chars, no control chars, no injections."""
    for name, value in fields.items():
        if value is None:
            continue
        raw = str(value)
        if len(raw) > _MAX_ARG_CHARS:
            return {
                "status": "error",
                "message": f"Invalid {name}: maximum length is {_MAX_ARG_CHARS} characters. Please shorten it and try again.",
            }
        if any(ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) in ("Cc", "Cf") for ch in raw):
            return {
                "status": "error",
                "message": f"Invalid {name}: control characters are not allowed. Provide plain text and try again.",
            }
        ok_in, reply, _guard = guards.check_input(None, raw)
        if not ok_in:
            return {
                "status": "error",
                "message": f"Invalid {name}: {reply}",
            }
    return None


def _check_global_write_cap() -> Optional[Dict[str, Any]]:
    """Limit write calls across all MCP clients to 30 per minute."""
    now = time.monotonic()
    with _write_cap_lock:
        cutoff = now - _WRITE_CAP_WINDOW_SECONDS
        while _write_timestamps and _write_timestamps[0] <= cutoff:
            _write_timestamps.popleft()
        if len(_write_timestamps) >= _WRITE_CAP_PER_MINUTE:
            return {
                "status": "error",
                "message": "Too many requests, try later. Please wait a minute before trying again.",
            }
        _write_timestamps.append(now)
    return None


def _sanitize_agent_result(result: Any, action: str) -> Dict[str, Any]:
    """Ensure tool results are dicts and never expose raw exception traces/paths."""
    if not isinstance(result, dict):
        return _internal_error(action)

    msg = str(result.get("message", ""))
    if result.get("status") == "error" and "unexpected error:" in msg.lower():
        return _internal_error(action)

    return _filter_result_strings(result)


# ==============================================================================
# Customer Tool Wrappers (registered on both doors)
# ==============================================================================

def desk_search_properties(
    area: Optional[str] = None,
    type: Optional[str] = None,
    listing: Optional[str] = None,
    max_budget: Optional[int] = None,
    property_id: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(
            area=area,
            type=type,
            listing=listing,
            property_id=property_id,
        )
        if arg_err:
            return arg_err
        result = search_properties(
            area=area,
            type=type,
            listing=listing,
            max_budget=max_budget,
            property_id=property_id,
        )
        return _sanitize_agent_result(result, "searching properties")
    except Exception:
        return _internal_error("searching properties")


def desk_find_free_slots(
    property_id: str,
    date: str,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(property_id=property_id, date=date)
        if arg_err:
            return arg_err
        result = find_free_slots(property_id=property_id, date=date)
        return _sanitize_agent_result(result, "checking available viewing slots")
    except Exception:
        return _internal_error("checking available viewing slots")


def desk_book_viewing(
    customer_name: str,
    property_id: str,
    viewing_time: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(
            customer_name=customer_name,
            property_id=property_id,
            viewing_time=viewing_time,
        )
        if arg_err:
            return arg_err
        if not dry_run:
            cap_err = _check_global_write_cap()
            if cap_err:
                return cap_err
        with _write_lock:
            result = book_viewing(
                customer_name=customer_name,
                property_id=property_id,
                viewing_time=viewing_time,
                dry_run=dry_run,
            )
        return _sanitize_agent_result(result, "booking the viewing")
    except Exception:
        return _internal_error("booking the viewing")


def desk_find_my_bookings(
    customer_name: str,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(customer_name=customer_name)
        if arg_err:
            return arg_err
        result = find_my_bookings(customer_name=customer_name)
        return _sanitize_agent_result(result, "looking up your bookings")
    except Exception:
        return _internal_error("looking up your bookings")


def desk_cancel_viewing(
    customer_name: str,
    booking_id: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(
            customer_name=customer_name,
            booking_id=booking_id,
        )
        if arg_err:
            return arg_err
        if not dry_run:
            cap_err = _check_global_write_cap()
            if cap_err:
                return cap_err
        with _write_lock:
            result = cancel_viewing(
                customer_name=customer_name,
                booking_id=booking_id,
                dry_run=dry_run,
            )
        return _sanitize_agent_result(result, "cancelling the viewing")
    except Exception:
        return _internal_error("cancelling the viewing")


def desk_reschedule_viewing(
    customer_name: str,
    booking_id: str,
    new_time: str,
    different_agent: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(
            customer_name=customer_name,
            booking_id=booking_id,
            new_time=new_time,
        )
        if arg_err:
            return arg_err
        if not dry_run:
            cap_err = _check_global_write_cap()
            if cap_err:
                return cap_err
        with _write_lock:
            result = reschedule_viewing(
                customer_name=customer_name,
                booking_id=booking_id,
                new_time=new_time,
                different_agent=different_agent,
                dry_run=dry_run,
            )
        return _sanitize_agent_result(result, "rescheduling the viewing")
    except Exception:
        return _internal_error("rescheduling the viewing")


# ==============================================================================
# Staff-Only Tool Implementations (registered ONLY on --role staff stdio)
# ==============================================================================

def desk_set_property_status(
    property_id: str,
    status: Literal["available", "booked"],
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(property_id=property_id, status=status)
        if arg_err:
            return arg_err

        clean_pid = str(property_id).strip() if property_id is not None else ""
        if not clean_pid:
            return {
                "status": "error",
                "message": (
                    "property_id is required. Call desk_search_properties to find the property ID, "
                    "then call desk_set_property_status again."
                ),
            }

        clean_status = str(status).strip().lower() if status is not None else ""
        if clean_status not in ("available", "booked"):
            return {
                "status": "error",
                "message": (
                    f"Invalid status '{status}'. Status must be 'available' or 'booked'. "
                    "Call desk_set_property_status again with status='available' or status='booked'."
                ),
            }

        cap_err = _check_global_write_cap()
        if cap_err:
            return cap_err

        with _write_lock:
            properties = load_properties()
            target = None
            for prop in properties:
                if str(prop.get("property_id", "")).strip() == clean_pid:
                    target = prop
                    break

            if target is None:
                return {
                    "status": "error",
                    "message": (
                        f"Property ID '{clean_pid}' was not found. "
                        "Call desk_search_properties to verify valid property IDs and try again."
                    ),
                }

            old_status = str(target.get("status", "")).strip().lower()
            if old_status == clean_status:
                return {
                    "status": "success",
                    "property_id": clean_pid,
                    "previous_status": old_status,
                    "new_status": clean_status,
                    "message": f"Property {clean_pid} is already marked as '{clean_status}'. No changes were needed.",
                }

            target["status"] = clean_status
            save_properties(properties)
            notify_staff(
                f"[Status updated] Property {clean_pid} ({make_property_name(target)}): "
                f"{old_status} -> {clean_status}"
            )

        return _filter_result_strings({
            "status": "success",
            "property_id": clean_pid,
            "previous_status": old_status,
            "new_status": clean_status,
            "message": f"Property {clean_pid} status updated from '{old_status}' to '{clean_status}'.",
        })
    except Exception:
        return _internal_error("updating property status")


def desk_staff_overview(
    date: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(date=date)
        if arg_err:
            return arg_err
        clean_date = str(date).strip() if date is not None and str(date).strip() else None
        if clean_date is not None:
            try:
                clean_date = datetime.strptime(clean_date, "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                return {
                    "status": "error",
                    "message": (
                        "date must be in YYYY-MM-DD format (for example '2026-11-23'). "
                        "Fix the date format or omit date to see all upcoming bookings."
                    ),
                }

        now = datetime.now()
        slots = load_slots()
        try:
            props_by_id = {str(p["property_id"]).strip(): p for p in load_properties()}
        except Exception:
            props_by_id = {}

        upcoming: List[tuple[datetime, Dict[str, Any]]] = []
        for slot in slots:
            if str(slot.get("status", "")).strip().lower() != "booked":
                continue

            slot_date = str(slot.get("date", "")).strip()
            slot_time = str(slot.get("time", "")).strip()
            if clean_date is not None and slot_date != clean_date:
                continue

            try:
                slot_dt = datetime.strptime(f"{slot_date} {slot_time}", "%Y-%m-%d %H:%M")
            except ValueError:
                continue

            if slot_dt <= now:
                continue

            pid = str(slot.get("property_id", "")).strip()
            prop = props_by_id.get(pid)
            prop_name = make_property_name(prop) if prop else ""
            upcoming.append(
                (
                    slot_dt,
                    {
                        "customer_name": str(slot.get("customer_name", "")).strip(),
                        "property_id": pid,
                        "property_name": prop_name,
                        "agent_name": str(slot.get("agent_name", "")).strip(),
                        "date": slot_date,
                        "time": slot_time,
                        "viewing_time": format_viewing_time(slot_dt),
                    },
                )
            )

        upcoming.sort(key=lambda item: item[0])
        bookings = [entry for _, entry in upcoming]

        if not bookings:
            scope_text = f"on {clean_date}" if clean_date else "in the schedule"
            return {
                "status": "success",
                "date": clean_date,
                "count": 0,
                "bookings": [],
                "message": f"No upcoming booked viewings found {scope_text}.",
            }

        lines = []
        for idx, b in enumerate(bookings, start=1):
            prop_label = f"Property {b['property_id']}"
            if b["property_name"]:
                prop_label += f" ({b['property_name']})"
            lines.append(
                f"{idx}. {b['viewing_time']} | {prop_label} | "
                f"Customer: {b['customer_name']} | Agent: {b['agent_name']}"
            )

        header = f"Upcoming booked viewings for {clean_date}:" if clean_date else "All upcoming booked viewings:"
        return _filter_result_strings({
            "status": "success",
            "date": clean_date,
            "count": len(bookings),
            "bookings": bookings,
            "message": f"{header}\n" + "\n".join(lines),
        })
    except Exception:
        return _internal_error("loading the staff overview")


# ==============================================================================
# Server Assembly and Auth
# ==============================================================================

def desk_search_faq(
    query: str,
) -> Dict[str, Any]:
    try:
        arg_err = _validate_text_args(query=query)
        if arg_err:
            return arg_err
        result = search_faq(query=query)
        return _sanitize_agent_result(result, "searching the FAQ documents")
    except Exception:
        return _internal_error("searching the FAQ documents")


def _wrap_for_door(fn: Any, tool_name: str, surface: str) -> Any:
    """Wrap tool execution with door-specific audit logging while preserving signature."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        res = fn(*args, **kwargs)
        if surface == "mcp-staff":
            guards.log_event("mcp-staff", "staff", "staff_tool", "called", f"{tool_name} {kwargs or args}")
        elif isinstance(res, dict) and res.get("status") == "error":
            msg_low = str(res.get("message", "")).lower()
            if msg_low.startswith("invalid ") or msg_low.startswith("too many requests"):
                guards.log_event("mcp-http", None, "input_or_cap", "blocked", f"{tool_name}: {res.get('message', '')}")
        return res

    return wrapper


def _get_http_host_port() -> tuple[str, int]:
    """Return HTTP bind host and port from DESK_HOST/DESK_PORT with safe local defaults."""
    host = (os.getenv("DESK_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    raw_port = (os.getenv("DESK_PORT") or "8765").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 8765
    return host, port


def create_server(include_staff_tools: bool) -> FastMCP:
    """Create a FastMCP instance with customer tools and optional staff-only tools."""
    host, port = _get_http_host_port()
    init_params = inspect.signature(FastMCP.__init__).parameters
    kwargs: Dict[str, Any] = {"name": "Desk Server"}
    if "host" in init_params:
        kwargs["host"] = host
    if "port" in init_params:
        kwargs["port"] = port
    if "streamable_http_path" in init_params:
        kwargs["streamable_http_path"] = "/mcp"

    server = FastMCP(**kwargs)
    surface = "mcp-staff" if include_staff_tools else "mcp-http"

    server.add_tool(
        _wrap_for_door(desk_search_properties, "desk_search_properties", surface),
        name="desk_search_properties",
        description=DESK_SEARCH_PROPERTIES_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_find_free_slots, "desk_find_free_slots", surface),
        name="desk_find_free_slots",
        description=DESK_FIND_FREE_SLOTS_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_book_viewing, "desk_book_viewing", surface),
        name="desk_book_viewing",
        description=DESK_BOOK_VIEWING_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_find_my_bookings, "desk_find_my_bookings", surface),
        name="desk_find_my_bookings",
        description=DESK_FIND_MY_BOOKINGS_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_cancel_viewing, "desk_cancel_viewing", surface),
        name="desk_cancel_viewing",
        description=DESK_CANCEL_VIEWING_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_reschedule_viewing, "desk_reschedule_viewing", surface),
        name="desk_reschedule_viewing",
        description=DESK_RESCHEDULE_VIEWING_CONTRACT,
    )
    server.add_tool(
        _wrap_for_door(desk_search_faq, "desk_search_faq", surface),
        name="desk_search_faq",
        description=DESK_SEARCH_FAQ_CONTRACT,
    )

    if include_staff_tools:
        server.add_tool(
            _wrap_for_door(desk_set_property_status, "desk_set_property_status", surface),
            name="desk_set_property_status",
            description=DESK_SET_PROPERTY_STATUS_CONTRACT,
        )
        server.add_tool(
            _wrap_for_door(desk_staff_overview, "desk_staff_overview", surface),
            name="desk_staff_overview",
            description=DESK_STAFF_OVERVIEW_CONTRACT,
        )

    return server


class BearerAuthMiddleware:
    """ASGI middleware enforcing 'Authorization: Bearer <DESK_SERVER_TOKEN>'."""

    def __init__(self, app: Any, expected_token: str) -> None:
        self.app = app
        self.expected_token = expected_token

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        auth_header = ""
        for raw_name, raw_value in scope.get("headers", []):
            if raw_name.lower() == b"authorization":
                auth_header = raw_value.decode("latin-1").strip()
                break

        parts = auth_header.split(None, 1)
        scheme = parts[0] if len(parts) == 2 else ""
        provided_token = parts[1].strip() if len(parts) == 2 else ""

        if (
            scheme.lower() != "bearer"
            or not provided_token
            or not hmac.compare_digest(provided_token, self.expected_token)
        ):
            guards.log_event(
                "mcp-http",
                None,
                "bearer_auth",
                "blocked",
                f"401 {scope.get('method', 'HTTP')} {scope.get('path', '/mcp')}",
            )
            response = JSONResponse(
                status_code=401,
                content={
                    "status": "error",
                    "message": (
                        "Unauthorized: missing or invalid Bearer token. "
                        "Include 'Authorization: Bearer <DESK_SERVER_TOKEN>' and retry."
                    ),
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _build_http_app(server: FastMCP, token: str) -> Any:
    """Build the StreamableHTTP Starlette app wrapped in Bearer token auth."""
    host, _ = _get_http_host_port()
    app_sig = inspect.signature(server.streamable_http_app).parameters
    app_kwargs: Dict[str, Any] = {}
    if "streamable_http_path" in app_sig:
        app_kwargs["streamable_http_path"] = "/mcp"
    if "host" in app_sig:
        app_kwargs["host"] = host

    starlette_app = server.streamable_http_app(**app_kwargs)
    return BearerAuthMiddleware(starlette_app, expected_token=token)


def _run_staff_door(admin_key: Optional[str]) -> None:
    expected_key = os.getenv("DESK_ADMIN_KEY") or ""
    if not expected_key:
        print(
            "Error: DESK_ADMIN_KEY is not set in .env or the environment. "
            "Add DESK_ADMIN_KEY to .env and restart.",
            file=sys.stderr,
        )
        sys.exit(1)

    provided_key = admin_key or ""
    if not provided_key or not hmac.compare_digest(provided_key, expected_key):
        print(
            "Error: Invalid or missing --admin-key for staff mode. "
            "Pass --admin-key matching DESK_ADMIN_KEY in .env.",
            file=sys.stderr,
        )
        sys.exit(1)

    server = create_server(include_staff_tools=True)
    server.run(transport="stdio")


def _run_customer_door() -> None:
    token = os.getenv("DESK_SERVER_TOKEN") or ""
    if len(token) < 32:
        print(
            "Error: DESK_SERVER_TOKEN is missing or shorter than 32 characters. "
            "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\" "
            "and set DESK_SERVER_TOKEN in .env.",
            file=sys.stderr,
        )
        sys.exit(1)

    host, port = _get_http_host_port()
    server = create_server(include_staff_tools=False)
    protected_app = _build_http_app(server, token=token)
    uvicorn.run(protected_app, host=host, port=port, log_level="warning")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prime Time Properties Desk MCP Server (stdio staff door or HTTP customer door)."
    )
    parser.add_argument(
        "--role",
        choices=["staff"],
        help="Run in staff mode over stdio (requires --admin-key).",
    )
    parser.add_argument(
        "--admin-key",
        help="Admin key matching DESK_ADMIN_KEY in .env (required with --role staff).",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run customer-only Streamable HTTP server on http://127.0.0.1:8765/mcp.",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="Run customer-only MCP server over stdio.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    load_dotenv()
    args = parse_args(argv)

    if sum(bool(x) for x in (args.http, args.role, args.stdio)) > 1:
        print(
            "Error: Choose only one mode: '--role staff --admin-key <key>', '--http', or '--stdio'.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.role == "staff":
        _run_staff_door(args.admin_key)
    elif args.http:
        _run_customer_door()
    elif args.stdio:
        create_server(include_staff_tools=False).run(transport="stdio")
    else:
        print(
            "Error: Specify a server mode: '--role staff --admin-key <key>' or '--http'.",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
