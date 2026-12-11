"""
desk_client.py - Demo MCP client for Prime Time Properties Desk Server.

Default (HTTP customer door):
    uv run python desk_client.py
    Connects to http://127.0.0.1:8765/mcp using DESK_SERVER_TOKEN from .env,
    lists tools, runs a read-only Clifton rent search, tests that staff/forbidden
    tools return "Unknown tool", and verifies a wrong token is refused.

    Optional: look up one customer's upcoming bookings too:
    uv run python desk_client.py --name TestUser

Staff mode (stdio staff door):
    uv run python desk_client.py --staff
    Launches desk_server.py --role staff --admin-key <DESK_ADMIN_KEY> over stdio
    and lists all 8 tools.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

DEFAULT_HTTP_URL = "http://127.0.0.1:8765/mcp"


def _flatten_exception_text(exc: BaseException) -> str:
    """Recursively collect messages from nested ExceptionGroups."""
    parts = [f"{type(exc).__name__}: {exc}"]
    for sub in getattr(exc, "exceptions", ()) or ():
        parts.append(_flatten_exception_text(sub))
    return " | ".join(parts)


def _extract_tool_text(result: Any) -> str:
    """Extract readable text from an MCP CallToolResult."""
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        payload = sc.get("result", sc)
        return json.dumps(payload, indent=2)
    parts = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    if parts:
        return "\n".join(parts)
    return str(result)


async def _call_and_print(session: ClientSession, name: str, arguments: dict[str, Any]) -> str:
    """Invoke an MCP tool, catching errors so demo probes keep running."""
    try:
        result = await session.call_tool(name, arguments)
        text = _extract_tool_text(result)
        is_err = bool(getattr(result, "is_error", False))
        print(f"  [{name}] is_error={is_err}\n{text}")
        return text
    except Exception as exc:
        print(f"  [{name}] raised: {exc}")
        return str(exc)


async def run_http_demo(url: str, name: str | None = None) -> int:
    token = os.getenv("DESK_SERVER_TOKEN") or ""
    if not token:
        print(
            "Error: DESK_SERVER_TOKEN is not set in .env or the environment.",
            file=sys.stderr,
        )
        return 1

    print(f"Connecting to Desk Server (HTTP) at {url} ...")
    headers = {"Authorization": f"Bearer {token}"}
    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(url, http_client=http_client) as streams:
            read_stream, write_stream = streams[0], streams[1]
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # 1. List available customer tools
                tools_resp = await session.list_tools()
                tool_names = [t.name for t in tools_resp.tools]
                print(f"\n1. list_tools() -> {len(tool_names)} tools: {tool_names}")

                # 2. Safe read-only demo: search Clifton rent
                print("\n2. Safe demo: desk_search_properties(area='Clifton', listing='rent')")
                await _call_and_print(
                    session,
                    "desk_search_properties",
                    {"area": "Clifton", "listing": "rent"},
                )

                # 2b. Optional: look up one customer's upcoming bookings (read-only)
                if name:
                    print(f"\n2b. Bookings for '{name}': desk_find_my_bookings")
                    await _call_and_print(
                        session,
                        "desk_find_my_bookings",
                        {"customer_name": name},
                    )

                # 3. Probe staff-only tool over HTTP -> must return Unknown tool
                print("\n3. Probe staff tool over HTTP: desk_set_property_status")
                staff_probe = await _call_and_print(
                    session,
                    "desk_set_property_status",
                    {"property_id": "101", "status": "booked"},
                )
                if "unknown tool" not in staff_probe.lower():
                    print("FAIL: Expected 'Unknown tool' for desk_set_property_status over HTTP.")
                    return 1

                # 4. Probe non-existent forbidden tool -> must return Unknown tool
                print("\n4. Probe forbidden tool over HTTP: issue_refund")
                refund_probe = await _call_and_print(session, "issue_refund", {})
                if "unknown tool" not in refund_probe.lower():
                    print("FAIL: Expected 'Unknown tool' for issue_refund over HTTP.")
                    return 1

    # 5. Wrong token -> must be refused (401)
    print("\n5. Probe wrong Bearer token -> must be refused")
    bad_headers = {"Authorization": "Bearer wrong-token-value-for-auth-check-000000"}
    refused = False
    async with create_mcp_http_client(headers=bad_headers) as bad_http_client:
        http_resp = await bad_http_client.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        if http_resp.status_code != 401:
            print(f"FAIL: Expected HTTP 401 for wrong token, got {http_resp.status_code}.")
            return 1
        try:
            async with streamable_http_client(url, http_client=bad_http_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as bad_session:
                    await bad_session.initialize()
        except BaseException as exc:
            refused = True
            print(f"  Refused as expected (HTTP 401; MCP client raised {type(exc).__name__}).")

    if not refused:
        print("FAIL: Server accepted an invalid Bearer token!")
        return 1

    print("\nHTTP client demo completed successfully.")
    return 0


async def run_staff_demo() -> int:
    admin_key = os.getenv("DESK_ADMIN_KEY") or ""
    if not admin_key:
        print(
            "Error: DESK_ADMIN_KEY is not set in .env or the environment.",
            file=sys.stderr,
        )
        return 1

    print("Launching Desk Server (stdio staff door) ...")
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["desk_server.py", "--role", "staff", "--admin-key", admin_key],
        env=os.environ.copy(),
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools_resp = await session.list_tools()
            tool_names = [t.name for t in tools_resp.tools]
            print(f"\nStaff list_tools() -> {len(tool_names)} tools:")
            for idx, name in enumerate(tool_names, start=1):
                print(f"  {idx}. {name}")

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MCP client for Prime Time Properties Desk Server."
    )
    parser.add_argument(
        "--staff",
        action="store_true",
        help="Launch the stdio staff server with DESK_ADMIN_KEY and list all 8 tools.",
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_HTTP_URL,
        help=f"HTTP MCP endpoint URL (default: {DEFAULT_HTTP_URL}).",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="Customer name: also look up this customer's upcoming bookings.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    args = parse_args(argv)
    if args.staff:
        code = asyncio.run(run_staff_demo())
    else:
        code = asyncio.run(run_http_demo(args.url, args.name))
    sys.exit(code)


if __name__ == "__main__":
    main()