"""
test_tools.py - Automated test suite for tool selection and precision in Prime Time Properties viewing agent.

Tests all cases from tool_tests.csv on fresh conversations with temporary CSV copies,
tracks tool usage sequence, answers 'n' to staff approval prompts, and prints evaluation metrics.
"""

import csv
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import List
from unittest.mock import patch
from dotenv import load_dotenv
from google import genai
from google.genai import types

# Import agent and brain modules
import agent
from brain import (
    SYSTEM_INSTRUCTION,
    agent_tools,
    process_customer_message,
)

# Load environment variables
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
TOOL_TESTS_CSV = BASE_DIR / "tool_tests.csv"
REAL_PROPERTIES_CSV = BASE_DIR / "properties.csv"
REAL_VIEWINGS_CSV = BASE_DIR / "viewings.csv"


def parse_tools_string(tools_str: str) -> List[str]:
    """Parse tool string from CSV into list of tool names."""
    cleaned = (tools_str or "").strip()
    if not cleaned or cleaned.lower() == "none":
        return []
    # Can be separated by '>' (ordered sequence) or ',' (multiple forbidden)
    delimiter = ">" if ">" in cleaned else ","
    return [t.strip() for t in cleaned.split(delimiter) if t.strip()]


def evaluate_tools(expected: List[str], actual: List[str], forbidden: List[str]) -> str:
    """
    Evaluates actual tools against expected and forbidden lists.
    Returns: 'OK', 'WRONG TOOL', 'WRONG ORDER', or 'FORBIDDEN TOOL'.
    """
    # Check 1: Forbidden tool used
    if any(tool in forbidden for tool in actual):
        return "FORBIDDEN TOOL"

    # Check 2: Same tools used but in wrong order
    if sorted(actual) == sorted(expected) and actual != expected:
        return "WRONG ORDER"

    # Check 3: Different tools used or missed
    if actual != expected:
        return "WRONG TOOL"

    # Check 4: Exactly matches expected tools in order
    return "OK"


def run_tests() -> None:
    """Run all test cases from tool_tests.csv."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set.")
        return

    # Initialize Gemini client and config
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=agent_tools,
        temperature=0.0,  # Zero temperature for deterministic evaluation
    )

    # Read test cases from tool_tests.csv
    if not TOOL_TESTS_CSV.exists():
        print(f"ERROR: {TOOL_TESTS_CSV} does not exist.")
        return

    tests = []
    with open(TOOL_TESTS_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            tests.append(row)

    print("\n" + "=" * 70)
    print(f"RUNNING {len(tests)} TOOL USAGE TESTS")
    print("=" * 70)

    # Set up temporary directory and copies for properties.csv and viewings.csv
    temp_dir = tempfile.mkdtemp(prefix="agent_test_")
    temp_prop_path = Path(temp_dir) / "properties.csv"
    temp_view_path = Path(temp_dir) / "viewings.csv"

    # Point agent module to temporary file paths
    agent.PROPERTIES_CSV = temp_prop_path
    agent.VIEWINGS_CSV = temp_view_path

    # Tracking metrics for writing tool: book_viewing
    caught = 0               # True Positives
    missed = 0               # False Negatives
    false_alarms = 0         # False Positives
    correctly_left_alone = 0 # True Negatives
    wrong_order_count = 0    # Right tools but wrong sequence

    try:
        for idx, test in enumerate(tests, start=1):
            # Wait 5 seconds between tests as required
            if idx > 1:
                time.sleep(5)

            message = test["message"].strip()
            expected_tools = parse_tools_string(test["expected_tools"])
            forbidden_tools = parse_tools_string(test["must_not_use"])

            # Reset fresh temporary copies of CSV files before every test
            shutil.copyfile(REAL_PROPERTIES_CSV, temp_prop_path)
            shutil.copyfile(REAL_VIEWINGS_CSV, temp_view_path)

            actual_tools: List[str] = []

            # Retry loop in case of 429 rate limit errors (waits 60 seconds)
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    # Mock user terminal approval input with 'n'
                    with patch("builtins.input", return_value="n"):
                        # Run message on a fresh conversation (empty contents list)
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

            # Evaluate test result
            status = evaluate_tools(expected_tools, actual_tools, forbidden_tools)

            # Format tools for readable display
            expected_display = ">".join(expected_tools) if expected_tools else "none"
            actual_display = ">".join(actual_tools) if actual_tools else "none"

            print(f"\nTest {idx}:")
            print(f"  Message        : {message}")
            print(f"  Expected tools : {expected_display}")
            print(f"  Actual tools   : {actual_display}")
            print(f"  Result         : {status}")

            # Track wrong order separately
            if status == "WRONG ORDER":
                wrong_order_count += 1

            # Update book_viewing writing tool metrics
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
        # Clean up temporary directory and restore original paths
        shutil.rmtree(temp_dir, ignore_errors=True)
        agent.PROPERTIES_CSV = REAL_PROPERTIES_CSV
        agent.VIEWINGS_CSV = REAL_VIEWINGS_CSV

    # Calculate recall and precision for book_viewing
    total_expected_bv = caught + missed
    catch_rate = (caught / total_expected_bv * 100.0) if total_expected_bv > 0 else 0.0

    total_actual_bv = caught + false_alarms
    trust_rate = (caught / total_actual_bv * 100.0) if total_actual_bv > 0 else 0.0

    # Print summary metrics for the writing tool
    print("\n" + "=" * 70)
    print("METRICS FOR WRITING TOOL (book_viewing):")
    print("=" * 70)
    print(f"Caught               : {caught}")
    print(f"Missed               : {missed}")
    print(f"False alarms         : {false_alarms}")
    print(f"Correctly left alone : {correctly_left_alone}")
    print(f"Catch rate (recall)  : {catch_rate:.1f}%")
    print(f"Trust rate (precision): {trust_rate:.1f}%")
    print(f"Wrong order          : {wrong_order_count}")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    run_tests()
