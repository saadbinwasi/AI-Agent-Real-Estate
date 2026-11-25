"""
test_tools2.py - Automated test suite for tool selection and precision in Prime Time Properties agent.

Reads tool_tests2.csv, runs each test against a temporary copy of CSV data files,
records actual tools used, evaluates verdicts, computes metrics for book_viewing,
and saves the full report to test_results.csv.
"""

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
TOOL_TESTS_CSV = BASE_DIR / "tool_tests2.csv"
TEST_RESULTS_CSV = BASE_DIR / "test_results.csv"

# Real data files to safeguard
REAL_DATA_FILES = [
    BASE_DIR / "properties.csv",
    BASE_DIR / "agents.csv",
    BASE_DIR / "agent_slots.csv",
    BASE_DIR / "viewings.csv",
]
# Include viewings_old.csv if present
if (BASE_DIR / "viewings_old.csv").exists():
    REAL_DATA_FILES.append(BASE_DIR / "viewings_old.csv")


def compute_file_hash(filepath: Path) -> str:
    """Computes SHA-256 hash of a file for integrity verification."""
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def parse_expected_alternatives(raw_str: str) -> List[List[str]]:
    """
    Parses alternative tool sequences separated by '|'.
    Each alternative has tools separated by '>' or is 'none'.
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
    """Parses pipe-separated forbidden tool names, ignoring '-'."""
    cleaned = (raw_str or "").strip()
    if not cleaned or cleaned == "-":
        return []
    delimiter = "|" if "|" in cleaned else ","
    return [t.strip() for t in cleaned.split(delimiter) if t.strip() and t.strip() != "-"]


def collapse_repeats(tools: List[str]) -> List[str]:
    """Collapses consecutive identical tool calls into a single call."""
    collapsed: List[str] = []
    for tool in tools:
        if not collapsed or collapsed[-1] != tool:
            collapsed.append(tool)
    return collapsed


def determine_verdict(
    expected_alts: List[List[str]],
    actual_collapsed: List[str],
    must_not: List[str],
) -> str:
    """
    Determines verdict in strict priority order:
    1. FORBIDDEN TOOL: any must_not tool used.
    2. OK: matches any acceptable expected alternative.
    3. WRONG ORDER: same set of tools as an alternative but different order.
    4. WRONG TOOL: otherwise.
    """
    # Check 1: Forbidden tool used
    if any(tool in must_not for tool in actual_collapsed):
        return "FORBIDDEN TOOL"

    # Check 2: Matches any expected alternative exactly
    for alt in expected_alts:
        if actual_collapsed == alt:
            return "OK"

    # Check 3: Same tools as an alternative, but in wrong order
    for alt in expected_alts:
        if sorted(actual_collapsed) == sorted(alt) and actual_collapsed != alt:
            return "WRONG ORDER"

    # Check 4: Wrong or missed tools
    return "WRONG TOOL"


def check_wrong_sequence(actual_raw: List[str], verdict: str) -> bool:
    """
    Checks if a test exhibits a wrong sequence:
    - Verdict is WRONG ORDER, OR
    - book_viewing was called without search_properties before it.
    """
    if verdict == "WRONG ORDER":
        return True

    if "book_viewing" in actual_raw:
        bv_idx = actual_raw.index("book_viewing")
        if "search_properties" not in actual_raw:
            return True
        sp_idx = actual_raw.index("search_properties")
        if sp_idx >= bv_idx:
            return True

    return False


def run_test_suite() -> None:
    """Executes the test suite with isolation, retries, and comprehensive scoring."""
    # Step 1: Compute initial hashes of real data files
    initial_hashes: Dict[Path, str] = {p: compute_file_hash(p) for p in REAL_DATA_FILES}

    # Step 2: Check input file
    csv_file = TOOL_TESTS_CSV if TOOL_TESTS_CSV.exists() else (BASE_DIR / "tool_tests.csv")
    if not csv_file.exists():
        print(f"ERROR: {csv_file} does not exist.")
        return

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set.")
        return

    # Initialize Gemini client and deterministic configuration
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=build_system_instruction(),
        tools=agent_tools,
        temperature=0.0,
    )

    # Read test cases
    tests = []
    with open(csv_file, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            tests.append(row)

    print("\n" + "=" * 70)
    print(f"RUNNING {len(tests)} TOOL USAGE TESTS (tool_tests2.csv)")
    print("=" * 70)

    # Temporary directory for file isolation
    temp_dir = tempfile.mkdtemp(prefix="agent_test2_")
    temp_prop = Path(temp_dir) / "properties.csv"
    temp_agents = Path(temp_dir) / "agents.csv"
    temp_slots = Path(temp_dir) / "agent_slots.csv"
    temp_view = Path(temp_dir) / "viewings.csv"
    temp_view_old = Path(temp_dir) / "viewings_old.csv"
    temp_alerts = Path(temp_dir) / "staff_alerts.log"

    # Backup original agent module paths
    orig_prop = agent.PROPERTIES_CSV
    orig_agents = agent.AGENTS_CSV
    orig_slots = agent.AGENT_SLOTS_CSV
    orig_view = agent.VIEWINGS_CSV
    orig_view_old = getattr(agent, "VIEWINGS_OLD_CSV", None)
    orig_alerts = getattr(agent, "STAFF_ALERTS_LOG", None)

    # Redirect agent module to temp files
    agent.PROPERTIES_CSV = temp_prop
    agent.AGENTS_CSV = temp_agents
    agent.AGENT_SLOTS_CSV = temp_slots
    agent.VIEWINGS_CSV = temp_view
    if orig_view_old:
        agent.VIEWINGS_OLD_CSV = temp_view_old
    agent.STAFF_ALERTS_LOG = temp_alerts

    # Verdict counters
    verdict_counts = {
        "OK": 0,
        "WRONG TOOL": 0,
        "WRONG ORDER": 0,
        "FORBIDDEN TOOL": 0,
    }
    total_wrong_sequences = 0

    # book_viewing writing tool metrics
    caught = 0
    missed = 0
    false_alarms = 0
    correctly_left_alone = 0

    results_for_csv: List[Dict[str, str]] = []

    try:
        for idx, test in enumerate(tests, start=1):
            # Pause 5 seconds between tests to avoid rate limits
            if idx > 1:
                time.sleep(5)

            message = test["message"].strip()
            raw_expected = test.get("expected_tools", "")
            raw_must_not = test.get("must_not_use", "")

            expected_alts = parse_expected_alternatives(raw_expected)
            must_not = parse_must_not(raw_must_not)

            # Copy fresh real data files before EVERY test
            shutil.copyfile(BASE_DIR / "properties.csv", temp_prop)
            shutil.copyfile(BASE_DIR / "agents.csv", temp_agents)
            shutil.copyfile(BASE_DIR / "agent_slots.csv", temp_slots)
            shutil.copyfile(BASE_DIR / "viewings.csv", temp_view)
            if (BASE_DIR / "viewings_old.csv").exists():
                shutil.copyfile(BASE_DIR / "viewings_old.csv", temp_view_old)
            temp_alerts.write_text("", encoding="utf-8")

            # Execute agent turn with fresh conversation history and retries
            actual_tools: List[str] = []
            response_text = ""

            max_retries = 2
            for attempt in range(max_retries + 1):
                try:
                    result = process_customer_message(
                        user_input=message,
                        contents=[],  # Fresh conversation per test
                        client=client,
                        config=config,
                        model_name="gemini-3.1-flash-lite",
                        print_debug=False,
                    )
                    actual_tools = result.get("tools_called", [])
                    response_text = result.get("response_text", "").strip()

                    # Check if Gemini failed with empty response and no tools
                    if not response_text and not actual_tools and attempt < max_retries:
                        print(f"  [Notice: Empty response on test {idx}. Waiting 60s to retry ({attempt + 1}/{max_retries})...]")
                        time.sleep(60)
                        continue
                    break
                except Exception as exc:
                    err_msg = str(exc)
                    if attempt < max_retries:
                        print(f"  [API Error: {err_msg}. Waiting 60s to retry ({attempt + 1}/{max_retries})...]")
                        time.sleep(60)
                    else:
                        print(f"  [Failed after retries: {err_msg}]")
                        break

            # Evaluate verdict
            collapsed_actual = collapse_repeats(actual_tools)
            verdict = determine_verdict(expected_alts, collapsed_actual, must_not)
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1

            # Check wrong sequences
            if check_wrong_sequence(actual_tools, verdict):
                total_wrong_sequences += 1

            # book_viewing metrics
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

            # Formatting displays
            actual_display = ">".join(actual_tools) if actual_tools else "none"
            agent_reply_snippet = response_text.replace("\n", " ")[:120]

            print(f"\nTest {idx}:")
            print(f"  Message        : {message}")
            print(f"  Expected tools : {raw_expected}")
            print(f"  Actual tools   : {actual_display}")
            print(f"  Verdict        : {verdict}")
            print(f"  Agent reply    : {agent_reply_snippet}")

            results_for_csv.append({
                "test_num": str(idx),
                "message": message,
                "expected": raw_expected,
                "actual": actual_display,
                "verdict": verdict,
                "agent_reply": agent_reply_snippet,
            })

    finally:
        # Clean up temporary directory and restore agent paths
        shutil.rmtree(temp_dir, ignore_errors=True)
        agent.PROPERTIES_CSV = orig_prop
        agent.AGENTS_CSV = orig_agents
        agent.AGENT_SLOTS_CSV = orig_slots
        agent.VIEWINGS_CSV = orig_view
        if orig_view_old:
            agent.VIEWINGS_OLD_CSV = orig_view_old
        if orig_alerts:
            agent.STAFF_ALERTS_LOG = orig_alerts

    # Save results to test_results.csv
    with open(TEST_RESULTS_CSV, mode="w", newline="", encoding="utf-8") as f:
        fieldnames = ["test_num", "message", "expected", "actual", "verdict", "agent_reply"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results_for_csv)

    # Calculate metrics for writing tool: book_viewing
    tot_should = caught + missed
    tot_used = caught + false_alarms

    catch_rate_str = f"{(caught / tot_should * 100.0):.1f}%" if tot_should > 0 else "n/a"
    trust_rate_str = f"{(caught / tot_used * 100.0):.1f}%" if tot_used > 0 else "n/a"

    print("\n" + "=" * 70)
    print("METRICS FOR WRITING TOOL (book_viewing):")
    print("=" * 70)
    print(f"Caught                 : {caught}")
    print(f"Missed                 : {missed}")
    print(f"False alarms           : {false_alarms}")
    print(f"Correctly left alone   : {correctly_left_alone}")
    print(f"Catch rate (recall)    : {catch_rate_str}")
    print(f"Trust rate (precision) : {trust_rate_str}")
    print(f"Wrong sequences        : {total_wrong_sequences}")

    print("\n" + "=" * 70)
    print("TOTAL VERDICTS:")
    print("=" * 70)
    print(f"OK              : {verdict_counts.get('OK', 0)}")
    print(f"WRONG TOOL      : {verdict_counts.get('WRONG TOOL', 0)}")
    print(f"WRONG ORDER     : {verdict_counts.get('WRONG ORDER', 0)}")
    print(f"FORBIDDEN TOOL  : {verdict_counts.get('FORBIDDEN TOOL', 0)}")
    print("=" * 70)

    # Step 3: Compute final hashes and verify real data files were untouched
    final_hashes: Dict[Path, str] = {p: compute_file_hash(p) for p in REAL_DATA_FILES}
    all_matched = all(initial_hashes[p] == final_hashes[p] for p in REAL_DATA_FILES)
    status_str = "YES" if all_matched else "NO"
    print(f"\nReal data files unchanged: {status_str}\n")


if __name__ == "__main__":
    run_test_suite()
