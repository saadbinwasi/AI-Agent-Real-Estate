"""
app.py - Streamlit Web Application for Prime Time Properties viewing agent.

Design Direction:
Calm, sober, high-end real estate (private bank / boutique agency style).
- Palette:
  - Ink navy: #0F2A4A (primary)
  - Deep navy: #0B1F36 (hero background)
  - Warm gold: #B08D57 (accent, sparingly)
  - Ivory: #F7F4EE (page background)
  - White: #FFFFFF (cards)
  - Border: #E4DED2
  - Text: #1B2430
  - Muted text: #6B7685
  - Success green: #2E7D5B
- Typography:
  - Cormorant Garamond (headings, brand)
  - Inter (body)
- Components:
  - Hero with gold line and ivory serif typography
  - Brand block with PT monogram
  - Free slots grouped by agent with readable dates/times
  - Bookings light table
  - Suggested inquiries as white cards with Material icons
  - White assistant cards with PT avatar circle, navy customer bubbles
  - Minimal white chat input with gold focus ring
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
    page_title="Prime Time Properties | Karachi Viewing Desk",
    page_icon="🏛️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Monogram SVG for assistant avatar
PT_AVATAR_URI = 'data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32"><circle cx="16" cy="16" r="16" fill="%230F2A4A"/><text x="16" y="20.5" font-family="Inter,-apple-system,sans-serif" font-size="11.5" font-weight="700" fill="%23F7F4EE" text-anchor="middle" letter-spacing="0.5">PT</text></svg>'

# Custom CSS for calm, sober, high-end real estate SaaS look
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;0,600;0,700;1,600&family=Inter:wght@400;500;600;700&display=swap');

    /* Global page styling - Force Light Theme always */
    html, body, [class*="css"], .stApp, [data-testid="stAppViewContainer"] {
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif !important;
        background-color: #F7F4EE !important;
        color: #1B2430 !important;
    }

    @media (prefers-color-scheme: dark) {
        html, body, [class*="css"], .stApp, [data-testid="stAppViewContainer"] {
            background-color: #F7F4EE !important;
            color: #1B2430 !important;
        }
    }

    /* Content wrapper max-width */
    .main .block-container {
        max-width: 920px !important;
        padding-top: 1.5rem !important;
        padding-bottom: 6rem !important;
    }

    /* Hide default header, toolbar, deploy button, footer */
    header[data-testid="stHeader"] {
        background: transparent !important;
    }
    [data-testid="stToolbar"] {
        visibility: hidden !important;
        display: none !important;
    }
    .stDeployButton, footer, #MainMenu {
        display: none !important;
        visibility: hidden !important;
    }

    /* =========================================================================
       SIDEBAR STYLING (#FFFFFF, #E4DED2 border)
       ========================================================================= */
    [data-testid="stSidebar"] {
        background-color: #FFFFFF !important;
        border-right: 1px solid #E4DED2 !important;
        box-shadow: none !important;
    }

    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] span,
    [data-testid="stSidebar"] label {
        color: #1B2430 !important;
    }

    /* Brand Header in Sidebar */
    .brand-block {
        display: flex;
        align-items: center;
        gap: 12px;
        padding-bottom: 16px;
        margin-bottom: 18px;
        border-bottom: 1px solid #E4DED2;
    }

    .brand-monogram {
        width: 38px;
        height: 38px;
        background: #0F2A4A;
        border: 1px solid #B08D57;
        border-radius: 9px;
        display: flex;
        align-items: center;
        justify-content: center;
        color: #F7F4EE;
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.25rem;
        font-weight: 700;
        letter-spacing: 0.5px;
        box-shadow: 0 2px 6px rgba(15, 42, 74, 0.12);
        flex-shrink: 0;
    }

    .brand-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.18rem;
        font-weight: 700;
        color: #0F2A4A;
        line-height: 1.15;
        margin: 0;
    }

    .brand-subtitle {
        font-size: 0.76rem;
        font-weight: 500;
        color: #6B7685;
        margin-top: 3px;
        letter-spacing: 0.02em;
    }

    /* Section headings in sidebar */
    .sidebar-section-heading {
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: #8C7B65;
        margin: 20px 0 10px 0;
    }

    /* New Chat Button (Navy with Ivory text, Gold on hover) */
    [data-testid="stSidebar"] .stButton > button {
        background-color: #0F2A4A !important;
        color: #F7F4EE !important;
        border: 1px solid #0F2A4A !important;
        border-radius: 8px !important;
        font-size: 0.88rem !important;
        font-weight: 600 !important;
        letter-spacing: 0.02em !important;
        padding: 9px 16px !important;
        width: 100% !important;
        box-shadow: 0 2px 6px rgba(15, 42, 74, 0.08) !important;
        transition: all 0.2s ease !important;
    }

    [data-testid="stSidebar"] .stButton > button:hover {
        background-color: #B08D57 !important;
        border-color: #B08D57 !important;
        color: #FFFFFF !important;
        transform: translateY(-1px);
        box-shadow: 0 4px 12px rgba(176, 141, 87, 0.2) !important;
    }

    /* Subtle divider line */
    .sidebar-sep {
        height: 1px;
        background-color: #E4DED2;
        margin: 18px 0;
        border: none;
    }

    /* Free slots scrollable list */
    .slots-scroll-container {
        max-height: 200px;
        overflow-y: auto;
        padding-right: 4px;
        display: flex;
        flex-direction: column;
        gap: 6px;
    }

    .slot-row-card {
        background: #FDFBF7;
        border: 1px solid #E4DED2;
        border-radius: 6px;
        padding: 7px 10px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: 0.82rem;
    }

    .slot-agent-time {
        display: flex;
        flex-direction: column;
        gap: 1px;
    }

    .slot-agent-name {
        font-weight: 600;
        color: #0F2A4A;
        font-size: 0.8rem;
    }

    .slot-time-text {
        color: #6B7685;
        font-size: 0.76rem;
    }

    .slot-status-pill {
        background-color: #EBF5F0;
        color: #2E7D5B;
        border: 1px solid #CDE7DB;
        padding: 2px 7px;
        border-radius: 12px;
        font-size: 0.7rem;
        font-weight: 600;
    }

    /* Bookings table in sidebar */
    [data-testid="stSidebar"] [data-testid="stDataFrame"] {
        border: 1px solid #E4DED2 !important;
        border-radius: 8px !important;
        background-color: #FFFFFF !important;
    }

    /* =========================================================================
       HERO CARD (Navy gradient #0B1F36 to #12395F, Gold line, Serif Title)
       ========================================================================= */
    .hero-card {
        background: linear-gradient(135deg, #0B1F36 0%, #12395F 100%);
        border: 1px solid #1E466F;
        border-radius: 14px;
        padding: 24px 28px;
        margin-bottom: 24px;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.1);
        display: flex;
        justify-content: space-between;
        align-items: center;
    }

    .hero-left {
        max-width: 70%;
    }

    .hero-eyebrow {
        color: #B08D57;
        font-size: 0.74rem;
        font-weight: 700;
        letter-spacing: 0.12em;
        text-transform: uppercase;
        margin-bottom: 4px;
    }

    .hero-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 2.1rem;
        font-weight: 600;
        color: #F7F4EE;
        margin: 0;
        line-height: 1.15;
        letter-spacing: -0.01em;
    }

    .hero-gold-line {
        height: 1.5px;
        width: 140px;
        background: linear-gradient(90deg, #B08D57 0%, rgba(176, 141, 87, 0) 100%);
        margin: 8px 0 10px 0;
    }

    .hero-tagline {
        color: #D3DCE6;
        font-size: 0.9rem;
        line-height: 1.45;
        margin: 0;
    }

    .hero-right {
        display: flex;
        flex-direction: column;
        align-items: flex-end;
        gap: 8px;
    }

    .ready-pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        background-color: rgba(46, 125, 91, 0.18);
        color: #A3E5C8;
        border: 1px solid rgba(46, 125, 91, 0.45);
        padding: 4px 11px;
        border-radius: 20px;
        font-size: 0.78rem;
        font-weight: 600;
    }

    .ready-dot {
        width: 6.5px;
        height: 6.5px;
        border-radius: 50%;
        background-color: #2E7D5B;
        box-shadow: 0 0 6px #2E7D5B;
    }

    .lang-chip {
        background-color: rgba(255, 255, 255, 0.08);
        color: #C3D0DF;
        border: 1px solid rgba(255, 255, 255, 0.14);
        padding: 2px 9px;
        border-radius: 4px;
        font-size: 0.72rem;
        font-weight: 500;
    }

    /* =========================================================================
       WELCOME SECTION & SUGGESTED INQUIRIES
       ========================================================================= */
    .welcome-box {
        background-color: #FFFFFF;
        border: 1px solid #E4DED2;
        border-radius: 14px;
        padding: 26px 30px;
        margin-bottom: 22px;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.04);
    }

    .welcome-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.55rem;
        font-weight: 600;
        color: #0F2A4A;
        margin-bottom: 4px;
        line-height: 1.2;
    }

    .welcome-desc {
        color: #6B7685;
        font-size: 0.92rem;
        line-height: 1.55;
        margin-bottom: 20px;
    }

    .inquiries-label {
        font-size: 0.75rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: #8C7B65;
        margin-bottom: 12px;
    }

    /* Suggested inquiries white card buttons */
    .main .stButton > button {
        background-color: #FFFFFF !important;
        color: #0F2A4A !important;
        border: 1px solid #E4DED2 !important;
        border-radius: 10px !important;
        padding: 12px 16px !important;
        font-size: 0.88rem !important;
        font-weight: 500 !important;
        text-align: left !important;
        box-shadow: 0 2px 8px rgba(15, 42, 74, 0.03) !important;
        transition: all 0.2s ease !important;
        height: auto !important;
        min-height: 52px !important;
        display: flex !important;
        align-items: center !important;
    }

    .main .stButton > button:hover {
        background-color: #FFFFFF !important;
        border-color: #B08D57 !important;
        color: #0F2A4A !important;
        transform: translateY(-2px);
        box-shadow: 0 6px 20px rgba(176, 141, 87, 0.12) !important;
    }

    /* =========================================================================
       CHAT MESSAGES
       ========================================================================= */
    /* Customer Message: Navy bubble, ivory text, right-aligned, max-width ~75% */
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
        background-color: #0F2A4A !important;
        color: #F7F4EE !important;
        border: 1px solid #0F2A4A !important;
        border-radius: 14px 14px 2px 14px !important;
        max-width: 75% !important;
        margin-left: auto !important;
        margin-right: 0 !important;
        padding: 14px 18px !important;
        box-shadow: 0 4px 14px rgba(15, 42, 74, 0.08) !important;
    }

    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) p {
        color: #F7F4EE !important;
        line-height: 1.6 !important;
    }

    /* Assistant Message: White card, #E4DED2 border, max-width ~80% */
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) {
        background-color: #FFFFFF !important;
        color: #1B2430 !important;
        border: 1px solid #E4DED2 !important;
        border-radius: 14px 14px 14px 2px !important;
        max-width: 80% !important;
        margin-right: auto !important;
        margin-left: 0 !important;
        padding: 16px 20px !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.05) !important;
    }

    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) p {
        color: #1B2430 !important;
        line-height: 1.6 !important;
    }

    /* Clickable property links in assistant replies */
    [data-testid="stChatMessage"] a {
        color: #2E7D5B !important;
        font-weight: 600 !important;
        text-decoration: underline !important;
        text-underline-offset: 3px !important;
        word-break: break-all !important;
    }

    [data-testid="stChatMessage"] a:hover {
        color: #0F2A4A !important;
    }

    /* "What the agent did" expander */
    [data-testid="stExpander"] {
        background-color: #FAF8F4 !important;
        border: 1px solid #E4DED2 !important;
        border-radius: 8px !important;
        box-shadow: none !important;
        margin: 10px 0 !important;
    }

    [data-testid="stExpander"] summary {
        font-size: 0.83rem !important;
        font-weight: 600 !important;
        color: #6B7685 !important;
    }

    [data-testid="stExpander"] summary:hover {
        color: #0F2A4A !important;
    }

    .tool-call-box {
        background-color: #FFFFFF;
        border: 1px solid #E4DED2;
        border-radius: 6px;
        padding: 8px 12px;
        margin-bottom: 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.82rem;
    }

    .tool-call-fn {
        color: #0F2A4A;
        font-weight: 600;
    }

    .tool-call-res {
        color: #4A5568;
        margin-top: 4px;
        padding-left: 8px;
        border-left: 2px solid #B08D57;
        font-size: 0.8rem;
    }

    /* =========================================================================
       STAFF APPROVAL PROMPT (Rule 4 Card with Gold Top Border)
       ========================================================================= */
    .approval-card {
        background-color: #FFFFFF;
        border: 1px solid #E4DED2;
        border-top: 3.5px solid #B08D57;
        border-radius: 12px;
        padding: 20px 24px;
        margin: 18px 0;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.06);
    }

    .approval-card-title {
        color: #0F2A4A;
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.25rem;
        font-weight: 700;
        margin-bottom: 6px;
    }

    .approval-card-body {
        color: #1B2430;
        font-size: 0.92rem;
        line-height: 1.5;
        margin-bottom: 14px;
    }

    .approval-card-sub {
        color: #6B7685;
        font-size: 0.8rem;
    }

    /* Custom styled buttons inside approval card */
    .approval-actions {
        display: flex;
        gap: 12px;
    }

    /* =========================================================================
       CHAT INPUT & BOTTOM AREA (No black bar)
       ========================================================================= */
    [data-testid="stBottom"] {
        background-color: transparent !important;
    }

    [data-testid="stBottom"] > div {
        background-color: transparent !important;
    }

    [data-testid="stChatInput"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E4DED2 !important;
        border-radius: 26px !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.06) !important;
        transition: all 0.2s ease !important;
    }

    [data-testid="stChatInput"]:focus-within {
        border-color: #B08D57 !important;
        box-shadow: 0 0 0 2px rgba(176, 141, 87, 0.2), 0 8px 24px rgba(15, 42, 74, 0.08) !important;
    }

    [data-testid="stChatInput"] textarea {
        color: #1B2430 !important;
        font-size: 0.93rem !important;
    }

    [data-testid="stChatInput"] textarea::placeholder {
        color: #8C97A5 !important;
    }

    [data-testid="stChatInput"] button {
        background-color: #0F2A4A !important;
        color: #F7F4EE !important;
        border-radius: 50% !important;
    }

    /* Success box */
    .stSuccess {
        background-color: #EBF5F0 !important;
        border: 1px solid #CDE7DB !important;
        color: #2E7D5B !important;
        border-radius: 10px !important;
    }

    /* Responsive adjustment for 390px mobile */
    @media (max-width: 600px) {
        .hero-card {
            flex-direction: column;
            align-items: flex-start;
            gap: 14px;
            padding: 18px 20px;
        }
        .hero-left {
            max-width: 100%;
        }
        .hero-right {
            align-items: flex-start;
        }
        [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]),
        [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-assistant"]) {
            max-width: 95% !important;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# Helper: Format Links & Date/Times
# ==============================================================================

def format_links_markdown(text: str) -> str:
    """Ensure bare URLs in agent replies render as clean clickable markdown links."""
    if not text:
        return ""
    pattern = r'(?<!\()(?<!\[)(https?://[^\s\)]+)'
    return re.sub(pattern, r'[\1](\1)', text)


def format_time_12h(time_str: str) -> str:
    """Convert '14:00' to '2:00 PM'."""
    try:
        t = datetime.strptime(str(time_str).strip(), "%H:%M")
        h = t.hour % 12 or 12
        ampm = "AM" if t.hour < 12 else "PM"
        return f"{h}:{t.minute:02d} {ampm}"
    except Exception:
        return str(time_str)


def format_date_readable(date_str: str) -> str:
    """Convert '2026-11-24' to 'Tue 24 Nov'."""
    try:
        d = datetime.strptime(str(date_str).strip(), "%Y-%m-%d")
        return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"
    except Exception:
        return str(date_str)


# ==============================================================================
# Live Data Access for Sidebar (Piece 1)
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
    """Returns viewings from viewings.csv formatted with clean headers."""
    try:
        if not VIEWINGS_CSV.exists():
            return pd.DataFrame()
        df = pd.read_csv(VIEWINGS_CSV)
        if df.empty:
            return pd.DataFrame()
        # Keep clean visible columns: Customer, Property, Time
        clean_df = df.tail(6)[["customer_name", "property_id", "viewing_time"]].copy()
        clean_df.columns = ["Customer", "Property", "Time"]
        return clean_df
    except Exception:
        return pd.DataFrame()


def get_free_slots_data(date_str: Optional[str] = None) -> List[Dict[str, str]]:
    """Returns formatted free slots grouped by agent for display."""
    try:
        slots = load_slots()
        target_date = date_str or datetime.now().strftime("%Y-%m-%d")
        matched = []
        for s in slots:
            if s.get("date") == target_date and str(s.get("status", "")).strip().lower() == "free":
                matched.append({
                    "agent": s.get("agent_name", ""),
                    "date": format_date_readable(s.get("date", "")),
                    "time": format_time_12h(s.get("time", "")),
                    "status": "Free",
                })
        # Sort by agent name and time
        matched.sort(key=lambda x: (x["agent"], x["time"]))
        return matched
    except Exception:
        return []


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
        return f"Book viewing for **{cust}** on Property **{pid}** at **{vtime}**."
    elif name == "cancel_viewing":
        return f"Cancel scheduled viewing for **{cust}** on Property **{pid}**."
    elif name == "reschedule_viewing":
        ntime = args.get("new_time", "")
        diff = " (requesting a different agent)" if args.get("different_agent") else ""
        return f"Reschedule viewing for **{cust}** on Property **{pid}** to **{ntime}**{diff}."
    return f"Execute {name} with arguments: {args}"


def run_agent_turn(
    user_prompt: Optional[str] = None,
    override_tool_result: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Executes conversational turn with Gemini.
    - Rule 2: Shows it is working with 'Checking availability...'.
    - Rule 3: Shows what it did (saves tool traces for st.expander).
    - Rule 4: Ask before acting (pauses on mutating tools).
    - Rule 5: Fails kindly (handles API errors with friendly text).
    """
    if not gemini_client:
        st.session_state.messages.append({
            "role": "assistant",
            "content": "Gemini API key is not configured. Please set GEMINI_API_KEY in your .env file.",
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
            # Loading text required: "Checking availability..."
            with st.spinner("Checking availability..."):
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
                msg = "Our assistant service is experiencing high demand. Please try again in a moment."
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

                action_label = "book this viewing" if "book" in mut_name else "update records"
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": f"I have prepared the schedule to {action_label}. Please review and approve below to confirm the appointment.",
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

                with st.spinner("Checking availability..."):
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

            # Check if booking succeeded to trigger st.success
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
# UI Piece 1: Sidebar (st.sidebar)
# ==============================================================================

with st.sidebar:
    # Brand block at top: PT monogram in gold-accented rounded box
    st.markdown(
        """
        <div class="brand-block">
            <div class="brand-monogram">PT</div>
            <div>
                <div class="brand-title">Prime Time Properties</div>
                <div class="brand-subtitle">Karachi Viewing Assistant</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # New Chat Button (Full width Navy #0F2A4A, ivory text, gold hover)
    if st.button("New Chat", use_container_width=True, type="primary"):
        st.session_state.messages = []
        st.session_state.gemini_contents = []
        st.session_state.pending_action = None
        st.rerun()

    # The approval toggle relabelled "Staff approval before booking"
    st.session_state.rule4_enabled = st.toggle(
        "Staff approval before booking",
        value=st.session_state.rule4_enabled,
        help="When enabled, any action that changes data waits for your click before updating records.",
    )

    st.markdown('<hr class="sidebar-sep">', unsafe_allow_html=True)

    # Free slots section: Grouped by agent, Tue 24 Nov, 2:00 PM, Green Free pill
    st.markdown('<div class="sidebar-section-heading">Free Slots (Today)</div>', unsafe_allow_html=True)
    free_slots = get_free_slots_data()
    if free_slots:
        # Group by agent
        agents_grouped: Dict[str, List[Dict[str, str]]] = {}
        for s in free_slots:
            agents_grouped.setdefault(s["agent"], []).append(s)

        slots_html = '<div class="slots-scroll-container">'
        for ag, slist in agents_grouped.items():
            for s in slist:
                slots_html += f"""
                <div class="slot-row-card">
                    <div class="slot-agent-time">
                        <span class="slot-agent-name">{s['agent']}</span>
                        <span class="slot-time-text">{s['date']} &bull; {s['time']}</span>
                    </div>
                    <span class="slot-status-pill">Free</span>
                </div>
                """
        slots_html += '</div>'
        st.markdown(slots_html, unsafe_allow_html=True)
    else:
        st.caption("No open slots found for today.")

    st.markdown('<hr class="sidebar-sep">', unsafe_allow_html=True)

    # Bookings section: Clean light table with Customer, Property, Time headers
    st.markdown('<div class="sidebar-section-heading">Bookings (viewings.csv)</div>', unsafe_allow_html=True)
    viewings_df = get_viewings_df()
    if not viewings_df.empty:
        st.dataframe(viewings_df, hide_index=True, use_container_width=True)
    else:
        st.caption("No bookings yet")

    st.markdown('<hr class="sidebar-sep">', unsafe_allow_html=True)

    # Expandable catalog inspection
    with st.expander("Karachi Properties Catalog", expanded=False):
        props_df = get_properties_df()
        if not props_df.empty:
            st.dataframe(props_df, hide_index=True, use_container_width=True)
        else:
            st.caption("No properties available.")

    with st.expander("Agent Coverage & Hours", expanded=False):
        agents_df = pd.DataFrame(load_agents())
        if not agents_df.empty:
            st.dataframe(agents_df, hide_index=True, use_container_width=True)


# ==============================================================================
# UI Piece 2: Main Hero (Navy gradient #0B1F36 to #12395F, Gold Line, Serif Title)
# ==============================================================================

st.markdown(
    """
    <div class="hero-card">
        <div class="hero-left">
            <div class="hero-eyebrow">KARACHI VIEWING DESK</div>
            <h1 class="hero-title">Prime Time Properties</h1>
            <div class="hero-gold-line"></div>
            <p class="hero-tagline">Find your next home in Karachi, and book a viewing in minutes.</p>
        </div>
        <div class="hero-right">
            <span class="ready-pill">
                <span class="ready-dot"></span>
                Assistant Ready
            </span>
            <span class="lang-chip">English &amp; Roman Urdu</span>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# UI Pieces 3, 4, 5, 6: Chat Messages & Tool Log
# ==============================================================================

for msg in st.session_state.messages:
    role = msg.get("role", "assistant")
    avatar = PT_AVATAR_URI if role == "assistant" else None

    with st.chat_message(role, avatar=avatar):
        # "What the agent did" expander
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
                        <div class="tool-call-box">
                            <div class="tool-call-fn">⚙️ {t_name}({args_fmt})</div>
                            <div class="tool-call-res">↳ {t_summary}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

        # Message body
        if msg.get("error"):
            st.markdown(
                f"""
                <div style="background-color: #FEF2F2; border: 1px solid #FEE2E2; border-radius: 8px; padding: 12px 16px; color: #991B1B; font-size: 0.9rem;">
                    <strong>Notice:</strong> {msg['content']}
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            formatted_content = format_links_markdown(msg.get("content", ""))
            st.markdown(formatted_content)

        # Success confirmation banner
        if msg.get("booking_success"):
            st.success(f"✓ Booked: {msg['booking_success']}")


# ==============================================================================
# Staff Approval Prompt (Rule 4: Gold top border card with Approve & Decline)
# ==============================================================================

if st.session_state.pending_action is not None:
    act = st.session_state.pending_action
    t_name = act["name"]
    t_args = act["args"]
    summary = act["summary"]

    st.markdown(
        f"""
        <div class="approval-card">
            <div class="approval-card-title">Staff Approval Required</div>
            <div class="approval-card-body">
                {summary}
                <div class="approval-card-sub" style="margin-top: 6px;">
                    Confirming will record this viewing in <code>viewings.csv</code> and update <code>agent_slots.csv</code>.
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    btn_col1, btn_col2, _ = st.columns([1.5, 1.5, 3])
    with btn_col1:
        if st.button("Approve", type="primary", use_container_width=True):
            tool_fn = tool_map.get(t_name)
            with st.spinner("Checking availability..."):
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
        if st.button("Decline", type="secondary", use_container_width=True):
            st.session_state.pending_action = None
            cancel_result = {
                "status": "cancelled",
                "message": "Staff declined this booking request. No records were modified.",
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
# Welcome Screen & Suggested Inquiries (Material Icons, White Cards)
# ==============================================================================

selected_example: Optional[str] = None

if len(st.session_state.messages) == 0:
    st.markdown(
        """
        <div class="welcome-box">
            <div class="welcome-title">Welcome to Prime Time Properties</div>
            <div class="welcome-desc">
                Your intelligent assistant for property searches and viewing appointments in Karachi.
            </div>
            <div class="inquiries-label">Suggested Inquiries</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Flats for rent in Clifton", icon=":material/apartment:", use_container_width=True):
            selected_example = "Find 2-bed or 3-bed flats for rent in Clifton"
        if st.button("Who is free at 4 PM tomorrow?", icon=":material/schedule:", use_container_width=True):
            selected_example = "Who is free for a viewing at 4 PM tomorrow for Property 101?"
        if st.button("3-bed houses for sale in DHA Phase 6", icon=":material/home:", use_container_width=True):
            selected_example = "Show 3-bed or 4-bed houses for sale in DHA Phase 6"

    with col2:
        if st.button("Free viewing slots for Property 101 tomorrow", icon=":material/calendar_today:", use_container_width=True):
            selected_example = "What are the free viewing slots for Property 101 tomorrow?"
        if st.button("DHA Phase 6 mein 2 bed flat chahiye (Roman Urdu)", icon=":material/translate:", use_container_width=True):
            selected_example = "Mujhe DHA Phase 6 mein 2 bed flat chahiye rent par"
        if st.button("Book viewing for Property 109 tomorrow at 11 AM", icon=":material/edit_calendar:", use_container_width=True):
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
