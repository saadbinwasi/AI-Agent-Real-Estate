"""
app.py - Streamlit Web Application for Prime Time Properties viewing agent.

Real Estate AI SaaS Visual Redesign:
- Design: Clean, modern, minimal Real Estate SaaS (Linear / Notion / CRM inspired)
- Color System (Light theme):
  - Main background: #F5F7FA
  - Sidebar background: #FFFFFF
  - Cards: #FFFFFF
  - Primary text: #1E293B
  - Secondary text: #64748B
  - Primary navy: #243B53
  - Accent green: #168B72
  - Borders: #E5EAF0
  - Subtle hover: #F1F5F9

Preserves 100% of existing functionality, backend logic, data helpers, session state,
multi-turn Gemini orchestration, and tool execution.
"""

import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from google import genai
from google.genai import types

# Import agent and brain tools and helpers
import agent
from agent import (
    AGENT_SLOTS_CSV,
    AGENTS_CSV,
    PROPERTIES_CSV,
    VIEWINGS_CSV,
    combined_free_slots_for_area,
    load_agents,
    load_properties,
    load_slots,
)
from brain import (
    agent_tools,
    build_system_instruction,
    call_gemini_with_retry,
    clean_reply,
    format_tool_result,
    tool_map,
)

# Load environment variables
load_dotenv()

# Page configuration
st.set_page_config(
    page_title="Prime Time Properties | Agent Desk",
    page_icon="🏢",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Comprehensive SaaS Light Theme CSS
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

    /* Global Typography & Backgrounds */
    html, body, [class*="css"], .stApp {
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif !important;
        background-color: #F5F7FA !important;
        color: #1E293B !important;
    }

    /* Main Container Padding & Clean Width */
    .main .block-container {
        padding-top: 1.5rem !important;
        padding-bottom: 5rem !important;
        max-width: 960px !important;
    }

    /* =========================================================================
       SIDEBAR STYLING (#FFFFFF background, #E5EAF0 border)
       ========================================================================= */
    [data-testid="stSidebar"] {
        background-color: #FFFFFF !important;
        border-right: 1px solid #E5EAF0 !important;
        box-shadow: none !important;
    }

    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] span,
    [data-testid="stSidebar"] label {
        color: #1E293B !important;
    }

    /* Sidebar Brand Header */
    .sidebar-brand-card {
        display: flex;
        align-items: center;
        gap: 12px;
        padding: 4px 0 16px 0;
        border-bottom: 1px solid #E5EAF0;
        margin-bottom: 18px;
    }

    .sidebar-brand-icon-box {
        width: 36px;
        height: 36px;
        background-color: #F1F5F9;
        border: 1px solid #E5EAF0;
        border-radius: 8px;
        display: flex;
        align-items: center;
        justify-content: center;
        color: #243B53;
        flex-shrink: 0;
    }

    .sidebar-brand-title {
        font-size: 0.98rem;
        font-weight: 700;
        color: #1E293B;
        line-height: 1.25;
        margin: 0;
    }

    .sidebar-brand-subtitle {
        font-size: 0.8rem;
        color: #64748B;
        margin-top: 2px;
    }

    /* Sidebar Section Titles */
    .sidebar-section-title {
        font-size: 0.78rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: #64748B;
        margin: 18px 0 8px 0;
    }

    /* Sidebar New Chat Button (Primary Navy #243B53) */
    [data-testid="stSidebar"] button[kind="primary"],
    [data-testid="stSidebar"] .stButton > button {
        background-color: #243B53 !important;
        color: #FFFFFF !important;
        border: 1px solid #243B53 !important;
        border-radius: 8px !important;
        font-weight: 500 !important;
        font-size: 0.88rem !important;
        padding: 8px 16px !important;
        width: 100% !important;
        box-shadow: 0 1px 2px rgba(0, 0, 0, 0.05) !important;
        transition: all 0.15s ease !important;
    }

    [data-testid="stSidebar"] button[kind="primary"]:hover,
    [data-testid="stSidebar"] .stButton > button:hover {
        background-color: #1B2D3F !important;
        border-color: #1B2D3F !important;
        color: #FFFFFF !important;
        transform: translateY(-1px);
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.08) !important;
    }

    /* Sidebar Toggle (Ask before acting) */
    [data-testid="stSidebar"] [data-testid="stToggle"] {
        padding: 6px 0;
    }

    /* Clean Subtle Separator */
    .sidebar-divider {
        height: 1px;
        background-color: #E5EAF0;
        margin: 16px 0;
        border: none;
    }

    /* Dataframe in Sidebar and Main Screen */
    [data-testid="stDataFrame"] {
        border: 1px solid #E5EAF0 !important;
        border-radius: 8px !important;
        overflow: hidden !important;
        background-color: #FFFFFF !important;
    }

    /* =========================================================================
       MAIN HEADER (White Card #FFFFFF, Border #E5EAF0)
       ========================================================================= */
    .saas-header-card {
        background-color: #FFFFFF;
        border: 1px solid #E5EAF0;
        border-radius: 12px;
        padding: 18px 24px;
        margin-bottom: 24px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.02);
    }

    .saas-header-left {
        display: flex;
        flex-direction: column;
        gap: 3px;
    }

    .saas-title-row {
        display: flex;
        align-items: center;
        gap: 10px;
    }

    .saas-header-title {
        color: #1E293B;
        font-size: 1.35rem;
        font-weight: 700;
        letter-spacing: -0.02em;
        margin: 0;
    }

    .saas-header-subtitle {
        color: #64748B;
        font-size: 0.88rem;
        display: flex;
        align-items: center;
        gap: 8px;
    }

    .lang-badge {
        background-color: #F1F5F9;
        color: #475569;
        font-size: 0.75rem;
        font-weight: 500;
        padding: 2px 8px;
        border-radius: 4px;
        border: 1px solid #E2E8F0;
    }

    /* Status Indicator: Assistant Ready (#168B72 Accent Green) */
    .status-pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        background-color: #F0FDF4;
        color: #168B72;
        border: 1px solid #DCFCE7;
        padding: 5px 12px;
        border-radius: 20px;
        font-size: 0.8rem;
        font-weight: 600;
    }

    .status-dot {
        width: 7px;
        height: 7px;
        border-radius: 50%;
        background-color: #168B72;
    }

    /* =========================================================================
       WELCOME SCREEN & SUGGESTION CARDS
       ========================================================================= */
    .welcome-container {
        background-color: #FFFFFF;
        border: 1px solid #E5EAF0;
        border-radius: 12px;
        padding: 28px 32px;
        margin-bottom: 24px;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.02);
    }

    .welcome-headline {
        font-size: 1.25rem;
        font-weight: 700;
        color: #1E293B;
        margin-bottom: 6px;
        letter-spacing: -0.01em;
    }

    .welcome-subtext {
        font-size: 0.92rem;
        color: #64748B;
        line-height: 1.55;
        margin-bottom: 20px;
    }

    .suggestions-heading {
        font-size: 0.82rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: #64748B;
        margin-bottom: 12px;
    }

    /* Example prompt card buttons */
    .main .stButton > button {
        background-color: #FFFFFF !important;
        color: #1E293B !important;
        border: 1px solid #E5EAF0 !important;
        border-radius: 8px !important;
        padding: 12px 14px !important;
        font-size: 0.88rem !important;
        font-weight: 500 !important;
        text-align: left !important;
        box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02) !important;
        transition: all 0.15s ease !important;
        height: auto !important;
        min-height: 48px !important;
        display: flex !important;
        align-items: center !important;
    }

    .main .stButton > button:hover {
        background-color: #F8FAFC !important;
        border-color: #CBD5E1 !important;
        color: #243B53 !important;
        transform: translateY(-1px);
        box-shadow: 0 2px 5px rgba(0, 0, 0, 0.04) !important;
    }

    /* =========================================================================
       CHAT MESSAGES & CONVERSATION EXPERIENCE
       ========================================================================= */
    [data-testid="stChatMessage"] {
        padding: 14px 18px !important;
        margin-bottom: 16px !important;
        border-radius: 10px !important;
        font-size: 0.93rem !important;
        line-height: 1.6 !important;
        max-width: 100% !important;
        box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02) !important;
    }

    /* User Message: Light slate background, clean border */
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
        background-color: #F1F5F9 !important;
        border: 1px solid #E2E8F0 !important;
        color: #1E293B !important;
    }

    /* Assistant Message: Clean white card, subtle border */
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) {
        background-color: #FFFFFF !important;
        border: 1px solid #E5EAF0 !important;
        color: #1E293B !important;
    }

    /* Links inside assistant messages (Accent Green #168B72) */
    [data-testid="stChatMessage"] a {
        color: #168B72 !important;
        font-weight: 500 !important;
        text-decoration: underline !important;
        text-underline-offset: 3px !important;
        word-break: break-all !important;
    }

    [data-testid="stChatMessage"] a:hover {
        color: #126e5a !important;
    }

    /* Avatars */
    [data-testid="chatAvatarIcon-user"],
    [data-testid="chatAvatarIcon-assistant"] {
        border-radius: 6px !important;
        width: 28px !important;
        height: 28px !important;
    }

    /* =========================================================================
       "WHAT THE AGENT DID" EXPANDER (SaaS Subtle Monospace Block)
       ========================================================================= */
    [data-testid="stExpander"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E5EAF0 !important;
        border-radius: 8px !important;
        box-shadow: none !important;
        margin: 10px 0 !important;
    }

    [data-testid="stExpander"] summary {
        font-size: 0.85rem !important;
        font-weight: 600 !important;
        color: #64748B !important;
        padding: 8px 14px !important;
    }

    [data-testid="stExpander"] summary:hover {
        color: #243B53 !important;
    }

    .saas-tool-block {
        background-color: #F8FAFC;
        border: 1px solid #E5EAF0;
        border-radius: 6px;
        padding: 10px 14px;
        margin-bottom: 8px;
        font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
        font-size: 0.82rem;
    }

    .saas-tool-header {
        color: #243B53;
        font-weight: 600;
        display: flex;
        align-items: center;
        gap: 6px;
    }

    .saas-tool-output {
        color: #475569;
        margin-top: 6px;
        padding-left: 10px;
        border-left: 2px solid #CBD5E1;
        line-height: 1.45;
    }

    /* =========================================================================
       RULE 4: ASK BEFORE ACTING (Confirmation Card)
       ========================================================================= */
    .saas-confirm-card {
        background-color: #FFFFFF;
        border: 1px solid #E5EAF0;
        border-left: 4px solid #EAB308;
        border-radius: 8px;
        padding: 16px 20px;
        margin: 16px 0;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.03);
    }

    .saas-confirm-title {
        color: #854D0E;
        font-size: 0.95rem;
        font-weight: 600;
        display: flex;
        align-items: center;
        gap: 8px;
        margin-bottom: 6px;
    }

    .saas-confirm-text {
        color: #1E293B;
        font-size: 0.9rem;
        line-height: 1.5;
        margin-bottom: 12px;
    }

    /* =========================================================================
       RULE 5: FAIL KINDLY (Subtle Alert Box)
       ========================================================================= */
    .saas-alert-box {
        background-color: #FEF2F2;
        border: 1px solid #FEE2E2;
        border-radius: 8px;
        padding: 14px 18px;
        color: #991B1B;
        font-size: 0.9rem;
        margin: 12px 0;
        display: flex;
        align-items: flex-start;
        gap: 10px;
    }

    /* =========================================================================
       CHAT INPUT FIELD (Bottom Bar)
       ========================================================================= */
    [data-testid="stChatInput"] {
        border-radius: 10px !important;
        background-color: #FFFFFF !important;
        border: 1px solid #E5EAF0 !important;
        box-shadow: 0 2px 6px rgba(0, 0, 0, 0.04) !important;
        transition: border-color 0.15s ease !important;
    }

    [data-testid="stChatInput"]:focus-within {
        border-color: #243B53 !important;
        box-shadow: 0 0 0 1px #243B53, 0 2px 6px rgba(0, 0, 0, 0.06) !important;
    }

    [data-testid="stChatInput"] textarea {
        color: #1E293B !important;
        font-size: 0.92rem !important;
    }

    [data-testid="stChatInput"] textarea::placeholder {
        color: #94A3B8 !important;
    }

    /* Success Toast / Banner */
    .stSuccess {
        background-color: #F0FDF4 !important;
        border: 1px solid #DCFCE7 !important;
        color: #166534 !important;
        border-radius: 8px !important;
    }

    /* Spinners */
    .stSpinner > div {
        border-top-color: #243B53 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# Helper: Auto-link URLs in markdown text
# ==============================================================================

def format_links_markdown(text: str) -> str:
    """Ensure plain URLs in agent replies render as clean clickable markdown links."""
    if not text:
        return ""
    # Look for bare URLs not already in markdown [text](url) format
    pattern = r'(?<!\()(?<!\[)(https?://[^\s\)]+)'
    return re.sub(pattern, r'[\1](\1)', text)


# ==============================================================================
# Helpers: Live Data Access for Sidebar (Seven Pieces: Piece 1)
# ==============================================================================

def get_properties_df() -> pd.DataFrame:
    """Returns properties as a DataFrame for st.dataframe display."""
    try:
        props = load_properties()
        if not props:
            return pd.DataFrame()
        df = pd.DataFrame(props)
        display_cols = ["property_id", "area", "type", "listing", "bedrooms", "price_pkr", "status"]
        valid_cols = [c for c in display_cols if c in df.columns]
        return df[valid_cols]
    except Exception:
        return pd.DataFrame()


def get_viewings_df() -> pd.DataFrame:
    """Returns viewings from viewings.csv as a DataFrame."""
    try:
        if not VIEWINGS_CSV.exists():
            return pd.DataFrame()
        df = pd.read_csv(VIEWINGS_CSV)
        return df
    except Exception:
        return pd.DataFrame()


def get_free_slots_df(date_str: Optional[str] = None) -> pd.DataFrame:
    """Returns free slots for agents for a given date."""
    try:
        slots = load_slots()
        target_date = date_str or datetime.now().strftime("%Y-%m-%d")
        matched = [
            {
                "Agent": s.get("agent_name", ""),
                "Date": s.get("date", ""),
                "Time": s.get("time", ""),
                "Status": s.get("status", ""),
            }
            for s in slots
            if s.get("date") == target_date and s.get("status") == "free"
        ]
        return pd.DataFrame(matched)
    except Exception:
        return pd.DataFrame()


# ==============================================================================
# Session State Initialization
# ==============================================================================

if "messages" not in st.session_state:
    st.session_state.messages = []

if "gemini_contents" not in st.session_state:
    st.session_state.gemini_contents = []

if "pending_action" not in st.session_state:
    st.session_state.pending_action = None

if "rule4_enabled" not in st.session_state:
    st.session_state.rule4_enabled = True


# ==============================================================================
# Gemini Client & Configuration
# ==============================================================================

api_key = os.getenv("GEMINI_API_KEY")
gemini_client = None
if api_key:
    try:
        gemini_client = genai.Client(api_key=api_key)
    except Exception:
        gemini_client = None


def get_agent_config() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=build_system_instruction(),
        tools=agent_tools,
        temperature=0.2,
    )


# ==============================================================================
# Agent Execution Engine (Preserving 100% Backend & Multi-turn Tool Logic)
# ==============================================================================

MUTATING_TOOLS = {"book_viewing", "cancel_viewing", "reschedule_viewing"}


def describe_pending_action(name: str, args: Dict[str, Any]) -> str:
    """Generates clear, concise text for human-in-the-loop review (Rule 4)."""
    cust = args.get("customer_name", "Customer")
    pid = args.get("property_id", "")
    if name == "book_viewing":
        vtime = args.get("viewing_time", "")
        return f"Confirm appointment for **{cust}** to view **Property {pid}** on **{vtime}**."
    elif name == "cancel_viewing":
        return f"Cancel scheduled viewing for **{cust}** on **Property {pid}**."
    elif name == "reschedule_viewing":
        ntime = args.get("new_time", "")
        diff = " (requesting a different agent)" if args.get("different_agent") else ""
        return f"Reschedule viewing for **{cust}** on **Property {pid}** to **{ntime}**{diff}."
    return f"Execute {name} with arguments: {args}"


def run_agent_turn(
    user_prompt: Optional[str] = None,
    override_tool_result: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Executes conversational turn with Gemini.
    - Rule 2: Shows it is working (st.spinner).
    - Rule 3: Shows what it did (saves tool traces for st.expander).
    - Rule 4: Ask before acting (pauses on mutating tools).
    - Rule 5: Fails kindly (handles API errors with friendly text).
    """
    if not gemini_client:
        st.session_state.messages.append({
            "role": "assistant",
            "content": "⚠️ Gemini API key is missing. Please set GEMINI_API_KEY in your `.env` file.",
            "tools": [],
            "error": True,
        })
        return

    config = get_agent_config()
    model_name = "gemini-3.1-flash-lite"
    turn_tools_recorded = []

    # New prompt from user
    if user_prompt:
        st.session_state.gemini_contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_prompt)],
            )
        )

    # Resume turn after Rule 4 Confirmation / Cancellation
    if override_tool_result:
        tool_name = override_tool_result["name"]
        tool_args = override_tool_result["args"]
        tool_res = override_tool_result["result"]
        other_parts = override_tool_result.get("other_parts", [])
        prior_recorded = override_tool_result.get("prior_recorded", [])

        turn_tools_recorded.extend(prior_recorded)
        turn_tools_recorded.append({
            "name": tool_name,
            "args": tool_args,
            "summary": format_tool_result(tool_name, tool_res),
            "result": tool_res,
        })

        mutating_part = types.Part.from_function_response(
            name=tool_name,
            response={"result": tool_res},
        )
        all_parts = other_parts + [mutating_part]

        st.session_state.gemini_contents.append(
            types.Content(
                role="tool",
                parts=all_parts,
            )
        )

    # Multi-turn resolution loop (up to 5 turns per user message)
    max_turns = 5
    turn_idx = 0

    while turn_idx < max_turns:
        turn_idx += 1

        try:
            # Rule 2: Show it is working
            spinner_label = (
                "Checking the diary & finding available slots..."
                if turn_idx > 1
                else "Prime Time Desk is checking Karachi listings & diary..."
            )
            with st.spinner(spinner_label):
                response = call_gemini_with_retry(
                    client=gemini_client,
                    model=model_name,
                    contents=st.session_state.gemini_contents,
                    config=config,
                )
        except Exception as exc:
            # Rule 5: Fail kindly
            err_str = str(exc)
            if "429" in err_str or "503" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                msg = "Gemini is busy. Please try again in a moment. (Rate limit reached)"
            else:
                msg = f"Unable to reach the assistant right now: {err_str}. Please try again shortly."
            
            st.session_state.messages.append({
                "role": "assistant",
                "content": msg,
                "tools": turn_tools_recorded,
                "error": True,
            })
            return

        function_calls = response.function_calls

        if function_calls:
            # Record Gemini's call intent
            if response.candidates and response.candidates[0].content:
                st.session_state.gemini_contents.append(response.candidates[0].content)

            # Check if any tool call changes data (Rule 4)
            mutating_fc = None
            for fc in function_calls:
                if fc.name in MUTATING_TOOLS and st.session_state.rule4_enabled:
                    mutating_fc = fc
                    break

            # If Rule 4 applies: execute non-mutating calls, then pause for human click
            if mutating_fc is not None:
                non_mutating_parts: List[types.Part] = []
                for fc in function_calls:
                    if fc == mutating_fc:
                        continue
                    fn_name = fc.name
                    fn_args = dict(fc.args or {})
                    tool_fn = tool_map.get(fn_name)
                    res = tool_fn(**fn_args) if tool_fn else {"status": "error", "message": "Tool not found"}
                    turn_tools_recorded.append({
                        "name": fn_name,
                        "args": fn_args,
                        "summary": format_tool_result(fn_name, res),
                        "result": res,
                    })
                    non_mutating_parts.append(
                        types.Part.from_function_response(name=fn_name, response={"result": res})
                    )

                mut_name = mutating_fc.name
                mut_args = dict(mutating_fc.args or {})

                st.session_state.pending_action = {
                    "name": mut_name,
                    "args": mut_args,
                    "summary": describe_pending_action(mut_name, mut_args),
                    "other_parts": non_mutating_parts,
                    "prior_recorded": turn_tools_recorded,
                }

                action_label = "book the viewing" if "book" in mut_name else "update records"
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": f"I have prepared the details to {action_label}. Please confirm below to write the appointment to the schedule.",
                    "tools": turn_tools_recorded,
                    "is_staged": True,
                })
                return

            # Normal path: execute all function calls directly
            tool_response_parts: List[types.Part] = []
            for fc in function_calls:
                fn_name = fc.name
                fn_args = dict(fc.args or {})
                tool_fn = tool_map.get(fn_name)

                with st.spinner(f"Running {fn_name}..."):
                    res = tool_fn(**fn_args) if tool_fn else {"status": "error", "message": "Tool not found"}

                summary = format_tool_result(fn_name, res)
                turn_tools_recorded.append({
                    "name": fn_name,
                    "args": fn_args,
                    "summary": summary,
                    "result": res,
                })

                tool_response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": res},
                    )
                )

            st.session_state.gemini_contents.append(
                types.Content(
                    role="tool",
                    parts=tool_response_parts,
                )
            )
            continue

        else:
            # Model generated final reply
            if response.candidates and response.candidates[0].content:
                st.session_state.gemini_contents.append(response.candidates[0].content)

            raw_text = ""
            if getattr(response, "text", None):
                raw_text = response.text
            elif response.candidates and response.candidates[0].content:
                for part in response.candidates[0].content.parts:
                    if getattr(part, "text", None):
                        raw_text += part.text

            clean_text = clean_reply(raw_text)

            # Check if booking succeeded to trigger st.success (Seven Pieces: Piece 7)
            success_badge = None
            for t in turn_tools_recorded:
                if t["name"] == "book_viewing" and t["result"].get("status") == "success":
                    success_badge = t["result"].get("message")
                    break

            st.session_state.messages.append({
                "role": "assistant",
                "content": clean_text,
                "tools": turn_tools_recorded,
                "booking_success": success_badge,
            })
            break


# ==============================================================================
# UI Piece 1: Sidebar (st.sidebar) - Redesigned Modern CRM Panel
# ==============================================================================

with st.sidebar:
    # Sidebar Brand Header with clean subtle icon
    st.markdown(
        """
        <div class="sidebar-brand-card">
            <div class="sidebar-brand-icon-box">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#243B53" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path>
                    <polyline points="9 22 9 12 15 12 15 22"></polyline>
                </svg>
            </div>
            <div>
                <div class="sidebar-brand-title">Prime Time Properties</div>
                <div class="sidebar-brand-subtitle">Karachi Viewing Assistant</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # New Chat Button (Primary Navy #243B53)
    if st.button("New Chat", use_container_width=True, type="primary"):
        st.session_state.messages = []
        st.session_state.gemini_contents = []
        st.session_state.pending_action = None
        st.rerun()

    # Rule 4: Ask Before Acting Toggle
    st.session_state.rule4_enabled = st.toggle(
        "Ask before acting (Rule 4)",
        value=st.session_state.rule4_enabled,
        help="When enabled, any action that changes data waits for your click before updating records.",
    )

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)

    # Section 1: Free Slots (Today)
    st.markdown('<div class="sidebar-section-title">Free Slots (Today)</div>', unsafe_allow_html=True)
    free_df = get_free_slots_df()
    if not free_df.empty:
        st.dataframe(free_df, hide_index=True, use_container_width=True)
    else:
        st.caption("No open slots found for today.")

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)

    # Section 2: Bookings (viewings.csv)
    st.markdown('<div class="sidebar-section-title">Bookings (viewings.csv)</div>', unsafe_allow_html=True)
    viewings_df = get_viewings_df()
    if not viewings_df.empty:
        recent_viewings = viewings_df.tail(6)[
            ["customer_name", "property_id", "viewing_time", "status"]
        ]
        st.dataframe(recent_viewings, hide_index=True, use_container_width=True)
    else:
        st.caption("No bookings recorded yet.")

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)

    # Expandable Properties Database
    with st.expander("Karachi Properties Catalog", expanded=False):
        props_df = get_properties_df()
        if not props_df.empty:
            st.dataframe(props_df, hide_index=True, use_container_width=True)
        else:
            st.caption("No properties available.")

    # Expandable Agent Schedules
    with st.expander("Agent Coverage & Hours", expanded=False):
        agents_df = pd.DataFrame(load_agents())
        if not agents_df.empty:
            st.dataframe(agents_df, hide_index=True, use_container_width=True)


# ==============================================================================
# UI Piece 2: Main Header (st.title / SaaS Header Card)
# ==============================================================================

st.markdown(
    """
    <div class="saas-header-card">
        <div class="saas-header-left">
            <div class="saas-title-row">
                <h1 class="saas-header-title">Prime Time Properties Desk</h1>
            </div>
            <div class="saas-header-subtitle">
                <span>Book a property viewing in Karachi</span>
                <span>&bull;</span>
                <span class="lang-badge">English &amp; Roman Urdu</span>
            </div>
        </div>
        <div>
            <span class="status-pill">
                <span class="status-dot"></span>
                Assistant Ready
            </span>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# UI Pieces 3, 4, 5, 6, 7: Chat History & Tool Expander
# ==============================================================================

for msg in st.session_state.messages:
    role = msg.get("role", "assistant")
    with st.chat_message(role):
        # Piece 5 & Rule 3: Show what it did (st.expander)
        tools = msg.get("tools", [])
        if tools:
            with st.expander("What the agent did", expanded=False):
                for t in tools:
                    t_name = t.get("name")
                    t_args = t.get("args", {})
                    t_summary = t.get("summary", "")
                    
                    args_fmt = ", ".join(
                        f"{k}='{v}'" if isinstance(v, str) else f"{k}={v}"
                        for k, v in t_args.items()
                    )
                    st.markdown(
                        f"""
                        <div class="saas-tool-block">
                            <div class="saas-tool-header">
                                <span>⚡</span> <span>{t_name}({args_fmt})</span>
                            </div>
                            <div class="saas-tool-output">
                                ↳ {t_summary}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

        # Content or Rule 5: Fail kindly
        if msg.get("error"):
            st.markdown(
                f"""
                <div class="saas-alert-box">
                    <span>⚠️</span>
                    <div>
                        <strong>Notice:</strong> {msg['content']}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            # Render message with clickable link enhancement
            formatted_content = format_links_markdown(msg.get("content", ""))
            st.markdown(formatted_content)

        # Piece 7: Success banner (st.success)
        if msg.get("booking_success"):
            st.success(f"✓ Booked: {msg['booking_success']}")


# ==============================================================================
# Rule 4: Ask Before Acting (Confirmation Card)
# ==============================================================================

if st.session_state.pending_action is not None:
    act = st.session_state.pending_action
    t_name = act["name"]
    t_args = act["args"]
    summary = act["summary"]

    st.markdown(
        f"""
        <div class="saas-confirm-card">
            <div class="saas-confirm-title">
                <span>⚠️</span> Confirmation Required (Rule 4: Ask before acting)
            </div>
            <div class="saas-confirm-text">
                {summary}
                <br>
                <small style="color: #64748B;">
                    This operation will update <code>viewings.csv</code> and reserve the slot in <code>agent_slots.csv</code>.
                </small>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    btn_col1, btn_col2, _ = st.columns([1.5, 1.5, 3])
    with btn_col1:
        btn_label = "Confirm booking" if "book" in t_name else "Confirm action"
        if st.button(f"✓ {btn_label}", type="primary", use_container_width=True):
            tool_fn = tool_map.get(t_name)
            with st.spinner("Executing confirmed action..."):
                result = tool_fn(**t_args) if tool_fn else {"status": "error", "message": "Tool not found"}

            st.session_state.pending_action = None
            run_agent_turn(
                user_prompt=None,
                override_tool_result={
                    "name": t_name,
                    "args": t_args,
                    "result": result,
                    "other_parts": act.get("other_parts", []),
                    "prior_recorded": act.get("prior_recorded", []),
                },
            )
            st.rerun()

    with btn_col2:
        if st.button("✕ Cancel", type="secondary", use_container_width=True):
            st.session_state.pending_action = None
            cancel_result = {
                "status": "cancelled",
                "message": "The customer clicked Cancel. The appointment was not booked and no data was changed.",
            }
            run_agent_turn(
                user_prompt=None,
                override_tool_result={
                    "name": t_name,
                    "args": t_args,
                    "result": cancel_result,
                    "other_parts": act.get("other_parts", []),
                    "prior_recorded": act.get("prior_recorded", []),
                },
            )
            st.rerun()


# ==============================================================================
# Rule 1: Start with Examples (Clean SaaS Welcome Screen)
# ==============================================================================

selected_example: Optional[str] = None

if len(st.session_state.messages) == 0:
    st.markdown(
        """
        <div class="welcome-container">
            <div class="welcome-headline">Welcome to Prime Time Properties</div>
            <div class="welcome-subtext">
                Your intelligent assistant for property searches and viewing appointments in Karachi.
            </div>
            <div class="suggestions-heading">Suggested Inquiries (Click to start):</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    c1, c2 = st.columns(2)
    with c1:
        if st.button("🏢 Flats for rent in Clifton", use_container_width=True):
            selected_example = "Find 2-bed or 3-bed flats for rent in Clifton"
        if st.button("🕒 Who is free at 4 PM tomorrow?", use_container_width=True):
            selected_example = "Who is free for a viewing at 4 PM tomorrow for Property 101?"
        if st.button("🏡 3-bed houses for sale in DHA Phase 6", use_container_width=True):
            selected_example = "Show 3-bed or 4-bed houses for sale in DHA Phase 6"

    with c2:
        if st.button("📅 Free viewing slots for Property 101 tomorrow", use_container_width=True):
            selected_example = "What are the free viewing slots for Property 101 tomorrow?"
        if st.button("🗣️ DHA Phase 6 mein 2 bed flat chahiye (Roman Urdu)", use_container_width=True):
            selected_example = "Mujhe DHA Phase 6 mein 2 bed flat chahiye rent par"
        if st.button("📝 Book viewing for Property 109 tomorrow at 11 AM", use_container_width=True):
            selected_example = "I want to book a viewing for Property 109 tomorrow at 11:00 AM. My name is Ali Khan"


# ==============================================================================
# UI Piece 7: Chat Input (st.chat_input)
# ==============================================================================

user_input = st.chat_input("Type a message... (e.g. 'Show flats for rent in Clifton', 'Book Property 101 tomorrow at 4 PM')")

active_prompt = selected_example or user_input
if active_prompt:
    st.session_state.messages.append({"role": "user", "content": active_prompt})
    run_agent_turn(user_prompt=active_prompt)
    st.rerun()
