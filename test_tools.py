"""
test_tools.py - Automated test suite for tool selection and precision in Prime Time Properties viewing agent.

Tests all cases from tool_tests.csv on fresh conversations with temporary CSV copies,
tracks tool usage sequence, and prints evaluation metrics for book_viewing.
"""

import csv
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import List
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

# Load environment variables from .env
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
TOOL_TESTS_CSV = BASE_DIR / "tool_tests.csv"
REAL_PROPERTIES_CSV = BASE_DIR / "properties.csv"
REAL_VIEWINGS_CSV = BASE_DIR / "viewings.csv"
REAL_AGENTS_CSV = BASE_DIR / "agents.csv"
REAL_AGENT_SLOTS_CSV = BASE_DIR / "agent_slots.csv"


def parse_tools_string(tools_str: str) -> List[str]:
    """
    Parse tool string from CSV into a list of tool names.
    Handles 'none', '>' delimited sequences, and ',' delimited forbidden tools.
    """
    cleaned = (tools_str or "").strip()
    if not cleaned or cleaned.lower() == "none":
        return []
    delimiter = ">" if ">" in cleaned else ","
    return [t.strip() for t in cleaned.split(delimiter) if t.strip()]


def collapse_repeats(tools: List[str]) -> List[str]:
    # Gemini sometimes re-checks the same property before booking, so the same
    # tool can appear twice in a row (search_properties, search_properties).
    # We count a repeat as one call, so only the order of DIFFERENT tools is judged.
    collapsed: List[str] = []
    for tool in tools:
        if not collapsed or collapsed[-1] != tool:
            collapsed.append(tool)
    return collapsed


def evaluate_tools(expected: List[str], actual: List[str], forbidden: List[str]) -> str:
    """
    Evaluates actual tools called against expected and forbidden lists.
    Returns: 'OK', 'WRONG TOOL', 'WRONG ORDER', or 'FORBIDDEN TOOL'.
    """
    # Check 1: Any forbidden tool used is an immediate violation
    if any(tool in forbidden for tool in actual):
        return "FORBIDDEN TOOL"

    # Check 2: Same tools called but in the wrong order
    if sorted(actual) == sorted(expected) and actual != expected:
        return "WRONG ORDER"

    # Check 3: Different tools called or missed
    if actual != expected:
        return "WRONG TOOL"

    # Check 4: Exactly matches expected tools in the correct order
    return "OK"


def run_tests() -> None:
    """
    Run all test cases from tool_tests.csv.
    Each test uses a fresh conversation and temporary copies of all CSV data files.
    """
    # Check if tool_tests.csv exists; if named tool_Test.csv, rename it
    legacy_file = BASE_DIR / "tool_Test.csv"
    if legacy_file.exists() and not TOOL_TESTS_CSV.exists():
        legacy_file.rename(TOOL_TESTS_CSV)

    if not TOOL_TESTS_CSV.exists():
        print(f"ERROR: {TOOL_TESTS_CSV} does not exist.")
        return

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set.")
        return

    # Initialize Gemini client and evaluation configuration with temperature 0.0 for deterministic output
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=build_system_instruction(),
        tools=agent_tools,
        temperature=0.0,
    )

    # Read test cases from tool_tests.csv
    tests = []
    with open(TOOL_TESTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            tests.append(row)

    print("\n" + "=" * 70)
    print(f"RUNNING {len(tests)} TOOL USAGE TESTS")
    print("=" * 70)

    # Set up temporary directory and paths for all data files
    temp_dir = tempfile.mkdtemp(prefix="agent_test_")
    temp_prop_path = Path(temp_dir) / "properties.csv"
    temp_view_path = Path(temp_dir) / "viewings.csv"
    temp_agents_path = Path(temp_dir) / "agents.csv"
    temp_slots_path = Path(temp_dir) / "agent_slots.csv"
    temp_alerts_path = Path(temp_dir) / "staff_alerts.log"

    # Save original paths to restore them in the finally block
    orig_prop_path = agent.PROPERTIES_CSV
    orig_view_path = agent.VIEWINGS_CSV
    orig_agents_path = agent.AGENTS_CSV
    orig_slots_path = agent.AGENT_SLOTS_CSV
    orig_alerts_path = getattr(agent, "STAFF_ALERTS_LOG", None)

    # Point agent module file constants to temporary copies
    agent.PROPERTIES_CSV = temp_prop_path
    agent.VIEWINGS_CSV = temp_view_path
    agent.AGENTS_CSV = temp_agents_path
    agent.AGENT_SLOTS_CSV = temp_slots_path
    agent.STAFF_ALERTS_LOG = temp_alerts_path

    # Tracking metrics for writing tool: book_viewing
    caught = 0               # True Positives: expected and called
    missed = 0               # False Negatives: expected but not called
    false_alarms = 0         # False Positives: not expected but called
    correctly_left_alone = 0 # True Negatives: not expected and not called
    wrong_order_count = 0    # Number of tests with wrong tool sequence

    try:
        for idx, test in enumerate(tests, start=1):
            # Wait 5 seconds between tests to stay within API rate limits
            if idx > 1:
                time.sleep(5)

            message = test["message"].strip()
            expected_tools = parse_tools_string(test.get("expected_tools", ""))
            forbidden_tools = parse_tools_string(test.get("must_not_use", ""))

            # Reset fresh temporary copies of all CSV data files before every test
            shutil.copyfile(REAL_PROPERTIES_CSV, temp_prop_path)
            shutil.copyfile(REAL_VIEWINGS_CSV, temp_view_path)
            shutil.copyfile(REAL_AGENTS_CSV, temp_agents_path)
            shutil.copyfile(REAL_AGENT_SLOTS_CSV, temp_slots_path)

            actual_tools: List[str] = []

            # Retry loop in case Gemini returns a 429 rate limit error (waits 60 seconds)
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    # Each test starts a NEW conversation with an empty contents list
                    result = process_customer_message(
                        user_input=message,
                        contents=[],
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

            # Compare actual tools with expected tools and must_not_use
            raw_tools = actual_tools  # keep the original list for printing
            actual_tools = collapse_repeats(actual_tools)  # a repeat counts as one call
            status = evaluate_tools(expected_tools, actual_tools, forbidden_tools)

            # Format tool names for clean, readable output
            expected_display = ">".join(expected_tools) if expected_tools else "none"
            actual_display = ">".join(actual_tools) if actual_tools else "none"
            raw_display = ">".join(raw_tools) if raw_tools else "none"

            print(f"\nTest {idx}:")
            print(f"  Message        : {message}")
            print(f"  Expected tools : {expected_display}")
            print(f"  Actual tools   : {actual_display}")
            print(f"  Actual tools (raw): {raw_display}")
            print(f"  Result         : {status}")

            # Track wrong sequence count separately
            if status == "WRONG ORDER":
                wrong_order_count += 1

            # Update book_viewing evaluation metrics
            expected_has_bv = "book_viewing" in expected_tools
            actual_has_bv = "book_viewing" in actual_tools

            if expected_has_bv and actual_has_bv:
                caught += 1
            elif expected_has_bv and not actual_has_bv:
                missed += 1
            elif not expected_has_bv and actual_has_bv:
                false_alarms += 1
            elif not expected_has_bv and not actual_has_bv:
                correctly_left_alone += 1

    finally:
        # Clean up temporary directory and restore agent module's original file path constants
        shutil.rmtree(temp_dir, ignore_errors=True)
        agent.PROPERTIES_CSV = orig_prop_path
        agent.VIEWINGS_CSV = orig_view_path
        agent.AGENTS_CSV = orig_agents_path
        agent.AGENT_SLOTS_CSV = orig_slots_path
        if orig_alerts_path:
            agent.STAFF_ALERTS_LOG = orig_alerts_path

    # Calculate recall and precision for book_viewing
    total_expected_bv = caught + missed
    catch_rate = (caught / total_expected_bv * 100.0) if total_expected_bv > 0 else 0.0

    total_actual_bv = caught + false_alarms
    trust_rate = (caught / total_actual_bv * 100.0) if total_actual_bv > 0 else 0.0

    # Print summary evaluation metrics for book_viewing
    print("\n" + "=" * 70)
    print("METRICS FOR WRITING TOOL (book_viewing):")
    print("=" * 70)
    print(f"Caught                 : {caught}")
    print(f"Missed                 : {missed}")
    print(f"False alarms           : {false_alarms}")
    print(f"Correctly left alone   : {correctly_left_alone}")
    print(f"Catch rate (recall)    : {catch_rate:.1f}%")
    print(f"Trust rate (precision) : {trust_rate:.1f}%")
    print(f"Wrong sequences        : {wrong_order_count}")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    run_tests()
