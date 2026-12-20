"""
add_faq_to_server.py - one-time patch: give Slack, MCP HTTP and the Gemini CLI the FAQ search tool.

It changes ONLY these two files, and only if their text is exactly as expected (otherwise it changes nothing):
  desk_server.py : adds the read-only tool desk_search_faq on both doors (HTTP menu 7 tools, staff menu 9)
  slack_bot.py   : lets the bot use desk_search_faq and switches the FAQ rules on for Slack

Run once, from the property_desk folder:   uv run python add_faq_to_server.py
Undo: git checkout desk_server.py slack_bot.py   (or copy the *.bak_faq files back)
"""

import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

SERVER_EDITS = [
    # 1) imports + contract (right after "import guards")
    (
        "\nimport guards\n",
        "\nimport guards\n"
        "from brain import SEARCH_FAQ_CONTRACT\n"
        "from rag_hybrid import search_faq\n"
        "\n"
        "DESK_SEARCH_FAQ_CONTRACT = SEARCH_FAQ_CONTRACT.replace(\"search_faq\", \"desk_search_faq\")\n",
    ),
    # 2) the tool itself (before the server-assembly helpers)
    (
        "def _wrap_for_door(",
        "def desk_search_faq(\n"
        "    query: str,\n"
        ") -> Dict[str, Any]:\n"
        "    try:\n"
        "        arg_err = _validate_text_args(query=query)\n"
        "        if arg_err:\n"
        "            return arg_err\n"
        "        result = search_faq(query=query)\n"
        "        return _sanitize_agent_result(result, \"searching the FAQ documents\")\n"
        "    except Exception:\n"
        "        return _internal_error(\"searching the FAQ documents\")\n"
        "\n\n"
        "def _wrap_for_door(",
    ),
    # 3) register it on both doors (after the reschedule tool, before the staff-only tools)
    (
        "        description=DESK_RESCHEDULE_VIEWING_CONTRACT,\n    )\n",
        "        description=DESK_RESCHEDULE_VIEWING_CONTRACT,\n    )\n"
        "    server.add_tool(\n"
        "        _wrap_for_door(desk_search_faq, \"desk_search_faq\", surface),\n"
        "        name=\"desk_search_faq\",\n"
        "        description=DESK_SEARCH_FAQ_CONTRACT,\n"
        "    )\n",
    ),
]

SLACK_EDITS = [
    ('    "desk_reschedule_viewing",\n}', '    "desk_reschedule_viewing",\n    "desk_search_faq",\n}'),
    (
        "build_system_instruction(include_faq=False)",
        "build_system_instruction(include_faq=True).replace(\"search_faq\", \"desk_search_faq\")",
    ),
]


def patched(path: Path, edits):
    text = path.read_text(encoding="utf-8")
    for old, new in edits:
        if text.count(old) != 1:
            raise SystemExit(
                f"STOP: in {path.name} I could not find this text exactly once, so NOTHING was changed:\n{old!r}\n"
                "Send me the output of:  grep -n \"import guards\\|_wrap_for_door\\|DESK_RESCHEDULE\\|ALLOWED_CUSTOMER_TOOLS\\|build_system_instruction\" desk_server.py slack_bot.py"
            )
        text = text.replace(old, new, 1)
    compile(text, path.name, "exec")  # syntax check before anything is written
    return text


def main() -> None:
    server, slack = BASE / "desk_server.py", BASE / "slack_bot.py"
    for p in (server, slack):
        if not p.exists():
            raise SystemExit(f"{p.name} not found: run this from the property_desk folder.")
    if "desk_search_faq" in server.read_text(encoding="utf-8"):
        raise SystemExit("desk_server.py already has desk_search_faq: nothing to do.")
    new_server = patched(server, SERVER_EDITS)
    new_slack = patched(slack, SLACK_EDITS)
    for p in (server, slack):
        shutil.copyfile(p, p.with_suffix(p.suffix + ".bak_faq"))
    server.write_text(new_server, encoding="utf-8")
    slack.write_text(new_slack, encoding="utf-8")
    print("Done. desk_server.py now has desk_search_faq (HTTP menu 7 tools, staff menu 9); slack_bot.py allows it.")
    print("Backups: desk_server.py.bak_faq, slack_bot.py.bak_faq. Restart the server, the Slack bot and the Gemini CLI.")


if __name__ == "__main__":
    main()
