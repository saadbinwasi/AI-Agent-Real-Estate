"""
test_tools.py - Test suite for tool selection and precision in Prime Time Properties agent.

Runs the agent on every message in tool_tests.csv using temporary copies of all CSV data
files, records tool calls, evaluates verdicts, and reports writing tool precision/recall.
"""

import builtins
import csv
import hashlib
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Tuple
from dotenv import load_dotenv
from google import genai
from google.genai import types

# Import agent and brain modules
import agent
from brain import (
    agent_tools,
    build_system_instruction,
    process_customer_message,
)

# Load environment variables
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
TOOL_TESTS_CSV = BASE_DIR / "tool_tests.csv"

# Automatically answer 'n' if any tool prompts for interactive y/n input
builtins.input = lambda *args, **kwargs: "n"

# Real data files to protect and verify
REAL_DATA_FILES = [
    BASE_DIR / "properties.csv",
    BASE_DIR / "agents.csv",
    BASE_DIR / "agent_slots.csv",
    BASE_DIR / "viewings.csv",
]
if (BASE_DIR / "viewings_log.csv").exists():
    REAL_DATA_FILES.append(BASE_DIR / "viewings_log.csv")
if (BASE_DIR / "viewings_old.csv").exists():
    REAL_DATA_FILES.append(BASE_DIR / "viewings_old.csv")


def compute_file_hash(filepath: Path) -> str:
    """Computes SHA-256 hash of a file for safety verification."""
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def parse_expected_alternatives(raw_str: str) -> List[List[str]]:
    """
    Parses expected tool alternatives separated by '|'.
    Each alternative has tools in order separated by '>' or is 'none'.
    Example: 'none|search_properties' -> [[], ['search_properties']]
    """
    cleaned = (raw_str or "").strip()
    if not cleaned:
        return [[]]
    alternatives = []
    for part in cleaned.split("|"):
        part = part.strip()
        if not part or part.lower() == "none":
            alternatives.append([])
        else:
            tools = [t.strip() for t in part.split(">") if t.strip()]
            alternatives.append(tools)
    return alternatives


def parse_must_not(raw_str: str) -> List[str]:
    """Parses forbidden tool names separated by ',' or '|'."""
    cleaned = (raw_str or "").strip()
    if not cleaned or cleaned == "-":
        return []
    delimiter = "|" if "|" in cleaned else ","
    return [t.strip() for t in cleaned.split(delimiter) if t.strip() and t.strip() != "-"]


def collapse_repeats(tools: List[str]) -> List[str]:
    """Collapses consecutive identical tool calls into one."""
    collapsed: List[str] = []
    for tool in tools:
        if not collapsed or collapsed[-1] != tool:
            collapsed.append(tool)
    return collapsed


def evaluate_tools(
    expected_alts: List[List[str]],
    actual_collapsed: List[str],
    must_not: List[str],
) -> str:
    """
    Evaluates actual tools against expected and forbidden lists.
    Priority:
    1. FORBIDDEN TOOL
    2. OK
    3. WRONG ORDER
    4. WRONG TOOL
    """
    # Check 1: Forbidden tool used
    if any(tool in must_not for tool in actual_collapsed):
        return "FORBIDDEN TOOL"

    # Check 2: Matches any expected alternative exactly
    for alt in expected_alts:
        if actual_collapsed == alt:
            return "OK"

    # Check 3: Same tools as an alternative, but wrong sequence
    for alt in expected_alts:
        if sorted(actual_collapsed) == sorted(alt) and actual_collapsed != alt:
            return "WRONG ORDER"

    # Check 4: Missing or extra tools
    return "WRONG TOOL"


def run_tests() -> None:
    """Runs all test cases from tool_tests.csv on isolated data copies."""
    if not TOOL_TESTS_CSV.exists():
        print(f"ERROR: {TOOL_TESTS_CSV} does not exist.")
        return

    # Compute initial hashes of real data files to ensure they remain untouched
    initial_hashes: Dict[Path, str] = {p: compute_file_hash(p) for p in REAL_DATA_FILES}

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set.")
        return

    # Initialize Gemini client
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=build_system_instruction(),
        tools=agent_tools,
        temperature=0.0,
    )

    # Read tests
    tests = []
    with open(TOOL_TESTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            tests.append(row)

    print("\n" + "=" * 70)
    print(f"RUNNING {len(tests)} TOOL USAGE TESTS")
    print("=" * 70)

    # Set up temporary working directory for isolated data files
    temp_dir = tempfile.mkdtemp(prefix="agent_test_tools_")
    temp_prop = Path(temp_dir) / "properties.csv"
    temp_agents = Path(temp_dir) / "agents.csv"
    temp_slots = Path(temp_dir) / "agent_slots.csv"
    temp_view = Path(temp_dir) / "viewings.csv"
    temp_view_log = Path(temp_dir) / "viewings_log.csv"
    temp_view_old = Path(temp_dir) / "viewings_old.csv"
    temp_alerts = Path(temp_dir) / "staff_alerts.log"

    # Save original agent paths
    orig_prop = agent.PROPERTIES_CSV
    orig_agents = agent.AGENTS_CSV
    orig_slots = agent.AGENT_SLOTS_CSV
    orig_view = agent.VIEWINGS_CSV
    orig_view_log = getattr(agent, "VIEWINGS_LOG_CSV", None)
    orig_view_old = getattr(agent, "VIEWINGS_OLD_CSV", None)
    orig_alerts = getattr(agent, "STAFF_ALERTS_LOG", None)

    # Re-point agent module variables to temporary copies
    agent.PROPERTIES_CSV = temp_prop
    agent.AGENTS_CSV = temp_agents
    agent.AGENT_SLOTS_CSV = temp_slots
    agent.VIEWINGS_CSV = temp_view
    if orig_view_log:
        agent.VIEWINGS_LOG_CSV = temp_view_log
    if orig_view_old:
        agent.VIEWINGS_OLD_CSV = temp_view_old
    agent.STAFF_ALERTS_LOG = temp_alerts

    # Writing tool (book_viewing) metrics
    caught = 0
    missed = 0
    false_alarms = 0
    correctly_left_alone = 0

    try:
        for idx, test in enumerate(tests, start=1):
            # Wait 5 seconds between tests to respect rate limits
            if idx > 1:
                time.sleep(5)

            message = test["message"].strip()
            raw_expected = test.get("expected_tools", "")
            raw_must_not = test.get("must_not_use", "")

            expected_alts = parse_expected_alternatives(raw_expected)
            must_not = parse_must_not(raw_must_not)

            # Fresh copy of real data files before EVERY test
            shutil.copyfile(BASE_DIR / "properties.csv", temp_prop)
            shutil.copyfile(BASE_DIR / "agents.csv", temp_agents)
            shutil.copyfile(BASE_DIR / "agent_slots.csv", temp_slots)
            shutil.copyfile(BASE_DIR / "viewings.csv", temp_view)
            if (BASE_DIR / "viewings_log.csv").exists():
                shutil.copyfile(BASE_DIR / "viewings_log.csv", temp_view_log)
            if (BASE_DIR / "viewings_old.csv").exists():
                shutil.copyfile(BASE_DIR / "viewings_old.csv", temp_view_old)
            temp_alerts.write_text("", encoding="utf-8")

            actual_tools: List[str] = []

            # Retry loop in case Gemini hits 429
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    result = process_customer_message(
                        user_input=message,
                        contents=[],  # Fresh empty conversation per test
                        client=client,
                        config=config,
                        model_name="gemini-3.1-flash-lite",
                        print_debug=False,
                    )
                    actual_tools = result.get("tools_called", [])
                    break
                except Exception as exc:
                    err_msg = str(exc)
                    if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                        print(f"  [429 Rate Limit encountered. Waiting 60s before retry... (Attempt {attempt + 1}/{max_retries})]")
                        time.sleep(60)
                    else:
                        print(f"  [Unexpected error: {exc}]")
                        break

            # Evaluate tools
            collapsed_actual = collapse_repeats(actual_tools)
            verdict = evaluate_tools(expected_alts, collapsed_actual, must_not)

            # Format tool displays
            actual_display = ">".join(actual_tools) if actual_tools else "none"

            print(f"\nTest {idx}:")
            print(f"  Message        : {message}")
            print(f"  Expected tools : {raw_expected}")
            print(f"  Actual tools   : {actual_display}")
            print(f"  Verdict        : {verdict}")

            # Update writing tool (book_viewing) metrics
            should_use_bv = any("book_viewing" in alt for alt in expected_alts)
            used_bv = "book_viewing" in actual_tools

            if should_use_bv and used_bv:
                caught += 1
            elif should_use_bv and not used_bv:
                missed += 1
            elif not should_use_bv and used_bv:
                false_alarms += 1
            else:
                correctly_left_alone += 1

    finally:
        # Clean up temporary directory and restore agent original file constants
        shutil.rmtree(temp_dir, ignore_errors=True)
        agent.PROPERTIES_CSV = orig_prop
        agent.AGENTS_CSV = orig_agents
        agent.AGENT_SLOTS_CSV = orig_slots
        agent.VIEWINGS_CSV = orig_view
        if orig_view_log:
            agent.VIEWINGS_LOG_CSV = orig_view_log
        if orig_view_old:
            agent.VIEWINGS_OLD_CSV = orig_view_old
        if orig_alerts:
            agent.STAFF_ALERTS_LOG = orig_alerts

    # Calculate metrics for writing tool: book_viewing
    tot_expected_bv = caught + missed
    tot_actual_bv = caught + false_alarms

    catch_rate_str = f"{(caught / tot_expected_bv * 100.0):.1f}%" if tot_expected_bv > 0 else "n/a"
    trust_rate_str = f"{(caught / tot_actual_bv * 100.0):.1f}%" if tot_actual_bv > 0 else "n/a"

    print("\n" + "=" * 70)
    print("METRICS FOR WRITING TOOL (book_viewing):")
    print("=" * 70)
    print(f"Caught                 : {caught}")
    print(f"Missed                 : {missed}")
    print(f"False alarms           : {false_alarms}")
    print(f"Correctly left alone   : {correctly_left_alone}")
    print(f"Catch rate (recall)    : {catch_rate_str}")
    print(f"Trust rate (precision) : {trust_rate_str}")
    print("=" * 70)

    # Check real data integrity
    final_hashes: Dict[Path, str] = {p: compute_file_hash(p) for p in REAL_DATA_FILES}
    all_matched = all(initial_hashes[p] == final_hashes[p] for p in REAL_DATA_FILES)
    status_str = "YES" if all_matched else "NO"
    print(f"\nReal data files unchanged: {status_str}\n")


if __name__ == "__main__":
    run_tests()
