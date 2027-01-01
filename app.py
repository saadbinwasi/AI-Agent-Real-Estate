"""
app.py - Streamlit Web Application for Prime Time Properties viewing agent.

Design Direction:
Calm, sober, high-end real estate (private bank / boutique agency style).
- Palette: ink navy #0F2A4A, deep navy #0B1F36, warm gold #B08D57, ivory #F7F4EE,
  white #FFFFFF, border #E3E7ED, text #1B2430, muted #6B7685, success green #2E7D5B.
- Typography: Cormorant Garamond (headings, brand) and Inter (body).

Only the look (CSS and layout) is designed here. The agent logic, tools, Rule 4 approval,
session state and widget behaviour are unchanged.

NEW (empty chat): ChatGPT-style landing. The search bar sits in the middle of the page with
suggestion rows underneath. Clicking a suggestion only FILLS the search bar (it does not send),
so the customer can add their own requirement and press Enter.
After the chat starts, the normal bottom chat input is used.
"""

import base64
import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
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
from chat_log import load_chat, new_chat_id, save_chat
import durable
import guards
import listings
import ai_usage
from brain import (
    agent_tools,
    build_system_instruction,
    call_gemini_with_retry,
    clean_reply,
    format_tool_result,
    is_connection_error,
    tool_map,
)

# Force Karachi timezone on cloud Linux containers (where default TZ is UTC)
os.environ["TZ"] = "Asia/Karachi"
try:
    time.tzset()
except Exception:
    pass

# Load environment variables
load_dotenv()

# Page configuration
st.set_page_config(
    page_title="Prime Time Properties | Karachi Viewing Desk",
    page_icon="🏛️",
    layout="wide",
    initial_sidebar_state="expanded",
)


@st.cache_resource
def _start_stdio_mcp_server() -> Optional[subprocess.Popen]:
    """Start desk_server.py in stdio mode inside this app container."""
    server_path = Path(__file__).resolve().parent / "desk_server.py"
    if not server_path.is_file():
        return None
    try:
        return subprocess.Popen(
            [sys.executable, str(server_path), "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(server_path.parent),
        )
    except Exception:
        return None


def get_stdio_mcp_status() -> str:
    """Return status of the in-app stdio MCP server without launching during bare unit tests."""
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is None:
            return "unavailable"
    except Exception:
        return "unavailable"
    proc = _start_stdio_mcp_server()
    if proc is not None and proc.poll() is None:
        return "running, started by this app"
    return "unavailable"

# Monogram SVG for assistant avatar
LOGO_PATH = Path(__file__).parent / "assets" / "logo.png"
LOGO_URI = "data:image/png;base64," + base64.b64encode(LOGO_PATH.read_bytes()).decode()
PT_AVATAR_URI = LOGO_URI  # chat avatar = company logo
PLACEHOLDER_PHOTO_PATH = Path(__file__).parent / "assets" / "photos_coming_soon.png"
PLACEHOLDER_PHOTO_URI = (
    "data:image/png;base64," + base64.b64encode(PLACEHOLDER_PHOTO_PATH.read_bytes()).decode()
    if PLACEHOLDER_PHOTO_PATH.is_file()
    else ""
)

# Suggestions shown under the centered search bar (icon, label shown, prompt put in the search bar).
# Clicking one only fills the search bar. The customer edits it and presses Enter.
SUGGESTIONS: List[Tuple[str, str, str]] = [
    (":material/sell:", "Sell my property", "I want to sell my property in "),
    (":material/key:", "Rent out my property", "I want to put my property on rent in  "),
    (":material/real_estate_agent:", "Buy a property", "I want to buy a property. Please show me the available options in "),
    (":material/search:", "Find a property to rent", "I am looking for a property on rent. Please show me the available options in"),
]

# Custom CSS: calm, sober, premium real estate look.
# Selectors use stable data-testid attributes (not auto-generated class names).
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;0,600;0,700;1,600&family=Inter:wght@400;500;600;700&display=swap');

    /* ---------- Global ---------- */
    html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
        background-color: #FFFFFF !important;
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif !important;
        color: #1B2430;
        overflow-x: hidden !important;
    }

    /* Content column: centered, readable width, no big empty space at the top */
    [data-testid="stMainBlockContainer"], [data-testid="stMain"] .block-container {
        max-width: 960px !important;
        padding: 2.2rem 1.5rem 7rem 1.5rem !important;
    }

    /* Header stays (it holds the sidebar open/close button) but becomes invisible */
    header[data-testid="stHeader"] {
        background: transparent !important;
        box-shadow: none !important;
    }
    /* Hide only Deploy, the main menu, the footer and the top colour strip */
    [data-testid="stDeployButton"], .stDeployButton, [data-testid="stAppDeployButton"],
    [data-testid="stMainMenu"], #MainMenu, footer, [data-testid="stDecoration"] {
        display: none !important;
        visibility: hidden !important;
    }
    /* ---------- Sidebar toggle icon (square with a left bar) and the collapsed icon rail ---------- */
    [data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"], [data-testid="collapsedControl"],
    [data-testid="stSidebarCollapseButton"] {
        display: flex !important;
        visibility: visible !important;
        width: 40px;
        height: 40px;
        align-items: center;
        justify-content: center;
        border-radius: 10px;
        cursor: pointer;
        background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='%230F2A4A' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'><rect x='3.5' y='4.5' width='17' height='15' rx='3'/><path d='M9.5 4.5v15'/></svg>") center / 22px 22px no-repeat !important;
    }
    [data-testid="stExpandSidebarButton"] *, [data-testid="stSidebarCollapsedControl"] *, [data-testid="collapsedControl"] *,
    [data-testid="stSidebarCollapseButton"] * {
        opacity: 0 !important;
    }
    [data-testid="stExpandSidebarButton"]:hover, [data-testid="stSidebarCollapsedControl"]:hover,
    [data-testid="collapsedControl"]:hover, [data-testid="stSidebarCollapseButton"]:hover {
        background-color: #F1F4F8 !important;
    }
    [data-testid="stSidebarHeader"] {
        padding: 0.7rem 0.9rem 0 0.9rem !important;
        min-height: 0 !important;
        height: auto !important;
        justify-content: flex-end !important;
    }

    /* Rail items are only visible while the sidebar is closed (desktop) */
    .rail-bg, .rail-newchat { display: none; }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-bg {
        display: block;
        position: fixed;
        top: 0;
        left: 0;
        bottom: 0;
        width: 60px;
        background: #FFFFFF;
        border-right: 1px solid #E3E7ED;
        z-index: 90;
    }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-newchat {
        display: block;
        position: fixed;
        top: 64px;
        left: 10px;
        width: 40px;
        height: 40px;
        border-radius: 10px;
        z-index: 120;
        background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='%230F2A4A' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'><path d='M11 5H7.5A3.5 3.5 0 0 0 4 8.5v8A3.5 3.5 0 0 0 7.5 20h8a3.5 3.5 0 0 0 3.5-3.5V13'/><path d='M17.5 3.8a1.9 1.9 0 0 1 2.7 2.7L12 14.7 8.6 15.4l.7-3.4z'/></svg>") center / 22px 22px no-repeat;
    }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-newchat:hover { background-color: #F1F4F8; }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stExpandSidebarButton"],
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stSidebarCollapsedControl"],
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="collapsedControl"] {
        position: fixed !important;
        top: 14px !important;
        left: 10px !important;
        z-index: 120 !important;
    }
    /* Small dark tooltips: "Toggle sidebar" and "New chat" */
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stExpandSidebarButton"]::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stSidebarCollapsedControl"]::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="collapsedControl"]::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-newchat::after {
        position: absolute;
        left: 50px;
        top: 50%;
        transform: translateY(-50%);
        background: #1F2937;
        color: #FFFFFF;
        font-size: 0.8rem;
        font-weight: 500;
        padding: 6px 12px;
        border-radius: 999px;
        white-space: nowrap;
        opacity: 0;
        pointer-events: none;
        transition: opacity 0.15s ease;
    }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stExpandSidebarButton"]::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stSidebarCollapsedControl"]::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="collapsedControl"]::after { content: "Toggle sidebar"; }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-newchat::after { content: "New chat"; }
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stExpandSidebarButton"]:hover::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stSidebarCollapsedControl"]:hover::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="collapsedControl"]:hover::after,
    body:has(section[data-testid="stSidebar"][aria-expanded="false"]) .rail-newchat:hover::after { opacity: 1; }
    @media (max-width: 1100px) {
        body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stMainBlockContainer"] {
            padding-left: 4.5rem !important;
        }
    }
    @media (max-width: 700px) {
        .rail-bg, .rail-newchat { display: none !important; }
    }

    /* ---------- Sidebar ---------- */
    [data-testid="stSidebar"], [data-testid="stSidebar"] > div {
        background-color: #FFFFFF !important;
    }
    [data-testid="stSidebar"] {
        border-right: 1px solid #E3E7ED !important;
    }
    [data-testid="stSidebarUserContent"] {
        padding: 0.6rem 1.2rem 2rem 1.2rem !important;
    }
    [data-testid="stSidebar"] label, [data-testid="stSidebar"] p {
        color: #1B2430;
    }
    .brand-block {
        display: flex;
        align-items: center;
        gap: 12px;
        padding-bottom: 16px;
        margin-bottom: 18px;
        border-bottom: 1px solid #E3E7ED;
    }
    .brand-monogram {
        width: 40px;
        height: 40px;
        background: #0F2A4A;
        border: 1px solid #B08D57;
        border-radius: 10px;
        display: flex;
        align-items: center;
        justify-content: center;
        color: #F7F4EE;
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.25rem;
        font-weight: 700;
        letter-spacing: 0.5px;
        flex-shrink: 0;
    }
    .brand-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.2rem;
        font-weight: 700;
        color: #0F2A4A;
        line-height: 1.15;
    }
    .brand-subtitle {
        font-size: 0.76rem;
        font-weight: 500;
        color: #6B7685;
        margin-top: 3px;
    }
    .sidebar-section-heading {
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: #8C7B65;
        margin: 6px 0 10px 0;
    }
    .sidebar-sep {
        height: 1px;
        background-color: #E3E7ED;
        margin: 18px 0;
        border: none;
    }

    /* Free slots: one card per agent, times as small green chips */
    .slots-scroll-container {
        display: flex;
        flex-direction: column;
        gap: 8px;
    }
    .agent-slot-card {
        background: #F8FAFC;
        border: 1px solid #E3E7ED;
        border-radius: 10px;
        padding: 10px 12px;
    }
    .agent-slot-head {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-bottom: 8px;
    }
    .agent-initial {
        width: 22px;
        height: 22px;
        border-radius: 50%;
        background: #0F2A4A;
        color: #FFFFFF !important;
        font-size: 0.7rem;
        font-weight: 700;
        display: flex;
        align-items: center;
        justify-content: center;
    }
    .agent-name {
        font-weight: 600;
        color: #0F2A4A !important;
        font-size: 0.86rem;
        flex: 1;
    }
    .agent-count {
        font-size: 0.7rem;
        font-weight: 600;
        color: #2E7D5B !important;
    }
    .slot-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 5px;
    }
    .slot-chip {
        background-color: #EBF5F0;
        color: #2E7D5B !important;
        border: 1px solid #CDE7DB;
        padding: 2px 8px;
        border-radius: 12px;
        font-size: 0.72rem;
        font-weight: 600;
    }

    .booking-card {
        border: 1px solid #E3E7ED;
        border-radius: 10px;
        padding: 9px 12px;
        margin-bottom: 8px;
        background: #FFFFFF;
    }
    .booking-top {
        display: flex;
        justify-content: space-between;
        align-items: baseline;
        gap: 8px;
    }
    .booking-name { font-weight: 600; color: #0F2A4A !important; font-size: 0.85rem; }
    .booking-prop { color: #8C7B65 !important; font-size: 0.74rem; font-weight: 600; white-space: nowrap; }
    .booking-time { color: #6B7685 !important; font-size: 0.78rem; margin-top: 3px; }

    [data-testid="stSidebar"] [data-testid="stDataFrame"] {
        border: 1px solid #E3E7ED !important;
        border-radius: 8px !important;
    }

    /* ---------- Buttons ---------- */
    /* Primary (New Chat, Approve): navy, ivory text, gold on hover */
    button[data-testid="stBaseButton-primary"] {
        background-color: #0F2A4A !important;
        border: 1px solid #0F2A4A !important;
        border-radius: 10px !important;
        font-weight: 600 !important;
        box-shadow: 0 2px 6px rgba(15, 42, 74, 0.10) !important;
        transition: all 0.2s ease !important;
    }
    button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primary"] * {
        color: #F7F4EE !important;
    }
    button[data-testid="stBaseButton-primary"]:hover {
        background-color: #B08D57 !important;
        border-color: #B08D57 !important;
        transform: translateY(-1px);
    }
    /* Secondary (Decline): white card, navy text, gold border on hover */
    [data-testid="stMain"] [data-testid="stButton"] button[data-testid="stBaseButton-secondary"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 10px !important;
        min-height: 52px !important;
        height: auto !important;
        padding: 12px 16px !important;
        justify-content: flex-start !important;
        text-align: left !important;
        box-shadow: 0 2px 8px rgba(15, 42, 74, 0.03) !important;
        transition: all 0.2s ease !important;
    }
    [data-testid="stMain"] [data-testid="stButton"] button[data-testid="stBaseButton-secondary"] > div {
        justify-content: flex-start !important;
        width: 100%;
    }
    [data-testid="stMain"] button[data-testid="stBaseButton-secondary"],
    [data-testid="stMain"] button[data-testid="stBaseButton-secondary"] * {
        color: #0F2A4A !important;
        font-weight: 500 !important;
        text-align: left !important;
    }
    [data-testid="stMain"] button[data-testid="stBaseButton-secondary"]:hover {
        border-color: #B08D57 !important;
        transform: translateY(-2px);
        box-shadow: 0 6px 20px rgba(176, 141, 87, 0.14) !important;
    }

    /* ---------- Hero ---------- */
    .hero-card {
        background: linear-gradient(135deg, #0B1F36 0%, #12395F 100%);
        border: 1px solid #1E466F;
        border-radius: 14px;
        padding: 26px 30px;
        margin-bottom: 22px;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.10);
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: 18px;
    }
    .hero-left { flex: 1; min-width: 0; }
    .hero-eyebrow {
        color: #C9A66B;
        font-size: 0.74rem;
        font-weight: 700;
        letter-spacing: 0.14em;
        text-transform: uppercase;
        margin-bottom: 6px;
    }
    .hero-card .hero-title {
        font-family: 'Cormorant Garamond', Georgia, serif !important;
        font-size: 2.4rem !important;
        font-weight: 600 !important;
        color: #F7F4EE !important;
        margin: 0 !important;
        padding: 0 !important;
        line-height: 1.15 !important;
        letter-spacing: -0.01em;
    }
    .hero-gold-line {
        height: 1.5px;
        width: 150px;
        background: linear-gradient(90deg, #B08D57 0%, rgba(176, 141, 87, 0) 100%);
        margin: 10px 0 12px 0;
    }
    .hero-card .hero-tagline {
        color: #D3DCE6 !important;
        font-size: 0.95rem;
        line-height: 1.45;
        margin: 0;
    }
    .hero-right {
        display: flex;
        flex-direction: row;
        flex-wrap: wrap;
        justify-content: flex-end;
        align-items: center;
        gap: 8px;
        flex-shrink: 0;
    }
    .ready-pill {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        background-color: rgba(46, 125, 91, 0.20);
        color: #A3E5C8;
        border: 1px solid rgba(46, 125, 91, 0.50);
        padding: 4px 12px;
        border-radius: 20px;
        font-size: 0.78rem;
        font-weight: 600;
        white-space: nowrap;
    }
    .ready-dot {
        width: 7px;
        height: 7px;
        border-radius: 50%;
        background-color: #3FB984;
        box-shadow: 0 0 6px #3FB984;
    }
    .lang-chip {
        background-color: rgba(255, 255, 255, 0.08);
        color: #C3D0DF;
        border: 1px solid rgba(255, 255, 255, 0.16);
        padding: 3px 10px;
        border-radius: 20px;
        font-size: 0.74rem;
        font-weight: 500;
        white-space: nowrap;
    }

    /* ---------- Chat messages ---------- */
    /* Default = assistant: white card */
    [data-testid="stChatMessage"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 14px 14px 14px 2px !important;
        padding: 16px 20px !important;
        width: fit-content !important;
        max-width: 85% !important;
        margin-right: auto !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.05) !important;
    }
    [data-testid="stChatMessage"] p, [data-testid="stChatMessage"] li {
        color: #1B2430;
        line-height: 1.6 !important;
    }
    /* Customer: navy bubble on the right */
    [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]),
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
        background-color: #0F2A4A !important;
        border-color: #0F2A4A !important;
        border-radius: 14px 14px 2px 14px !important;
        max-width: 75% !important;
        margin-left: auto !important;
        margin-right: 0 !important;
        box-shadow: 0 4px 14px rgba(15, 42, 74, 0.10) !important;
    }
    [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) *,
    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) * {
        color: #F7F4EE !important;
    }
    [data-testid="stChatMessageAvatarUser"], [data-testid="chatAvatarIcon-user"] {
        display: none !important;
    }
    [data-testid="stChatMessage"] a {
        color: #2E7D5B !important;
        font-weight: 600 !important;
        text-decoration: underline !important;
        text-underline-offset: 3px !important;
        word-break: break-all !important;
    }
    [data-testid="stChatMessage"] a:hover { color: #0F2A4A !important; }

    /* "What the agent did" expander */
    [data-testid="stExpander"] {
        background-color: #F8FAFC !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 8px !important;
        box-shadow: none !important;
        margin: 8px 0 !important;
    }
    [data-testid="stExpander"] summary { font-size: 0.83rem !important; font-weight: 600 !important; }
    [data-testid="stExpander"] summary, [data-testid="stExpander"] summary * { color: #6B7685 !important; }
    [data-testid="stExpander"] summary:hover, [data-testid="stExpander"] summary:hover * { color: #0F2A4A !important; }

    .tool-call-box {
        background-color: #FFFFFF;
        border: 1px solid #E3E7ED;
        border-radius: 6px;
        padding: 8px 12px;
        margin-bottom: 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.8rem;
        word-break: break-word;
    }
    .tool-call-fn { color: #0F2A4A; font-weight: 600; }
    .tool-call-res {
        color: #4A5568;
        margin-top: 4px;
        padding-left: 8px;
        border-left: 2px solid #B08D57;
        font-size: 0.78rem;
    }

    /* ---------- Staff approval card (gold top border) ---------- */
    [data-testid="stVerticalBlockBorderWrapper"]:has(.approval-marker) {
        background-color: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-top: 3.5px solid #B08D57 !important;
        border-radius: 12px !important;
        padding: 12px 18px 8px 18px !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.07) !important;
        margin: 14px 0 !important;
    }
    .approval-card-title {
        color: #0F2A4A;
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.3rem;
        font-weight: 700;
        margin-bottom: 6px;
    }
    .approval-card-body {
        color: #1B2430;
        font-size: 0.93rem;
        line-height: 1.55;
        margin-bottom: 8px;
    }
    .approval-card-sub { color: #6B7685; font-size: 0.8rem; margin-top: 6px; }

    /* ---------- Chat input at the bottom (used after the chat has started) ---------- */
    [data-testid="stBottom"], [data-testid="stBottom"] > div {
        background-color: #FFFFFF !important;
    }
    [data-testid="stBottomBlockContainer"] {
        max-width: 960px !important;
        padding-bottom: 1.4rem !important;
    }
    [data-testid="stChatInput"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 26px !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.06) !important;
        transition: all 0.2s ease !important;
    }
    [data-testid="stChatInput"] > div, [data-testid="stChatInput"] textarea {
        background-color: transparent !important;
        border: none !important;
        box-shadow: none !important;
    }
    [data-testid="stChatInput"]:focus-within {
        border-color: #B08D57 !important;
        box-shadow: 0 0 0 2px rgba(176, 141, 87, 0.22), 0 8px 24px rgba(15, 42, 74, 0.08) !important;
    }
    [data-testid="stChatInput"] textarea { color: #1B2430 !important; font-size: 0.93rem !important; }
    [data-testid="stChatInput"] textarea::placeholder { color: #8C97A5 !important; }
    [data-testid="stChatInput"] button { background-color: #0F2A4A !important; border-radius: 50% !important; }
    [data-testid="stChatInput"] button svg { color: #F7F4EE !important; fill: #F7F4EE !important; }

    /* Booking confirmation banner */
    [data-testid="stAlert"] { border-radius: 10px !important; }

    /* ---------- Centered welcome (empty chat) ---------- */
    .empty-state {
        text-align: center;
        margin-top: 11vh;
        margin-bottom: 26px;
        padding: 0 8px;
    }
    .empty-state .greet-line1 {
        font-family: 'Cormorant Garamond', Georgia, serif !important;
        font-size: 2.7rem;
        font-weight: 600;
        line-height: 1.15;
        color: #0F2A4A !important;
        letter-spacing: -0.01em;
    }
    .empty-state .greet-line2 {
        font-family: 'Cormorant Garamond', Georgia, serif !important;
        font-size: 2.7rem;
        font-weight: 600;
        line-height: 1.2;
        margin-top: 4px;
        background: linear-gradient(90deg, #0F2A4A 0%, #8A6A3B 100%);
        -webkit-background-clip: text;
        background-clip: text;
        -webkit-text-fill-color: transparent;
        color: transparent !important;
    }

    /* ---------- Centered search bar (empty chat) ---------- */
    [data-testid="stForm"] {
        max-width: 760px !important;
        margin: 0 auto !important;
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 32px !important;
        padding: 8px 10px 8px 22px !important;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.07) !important;
        transition: all 0.2s ease;
    }
    [data-testid="stForm"]:focus-within {
        border-color: #B08D57 !important;
        box-shadow: 0 0 0 2px rgba(176, 141, 87, 0.22), 0 8px 24px rgba(15, 42, 74, 0.08) !important;
    }
    [data-testid="stForm"] [data-testid="stHorizontalBlock"] {
        align-items: center !important;
        flex-wrap: nowrap !important;
        gap: 8px !important;
    }
    [data-testid="stForm"] [data-testid="stColumn"] { min-width: 0 !important; }
    [data-testid="stForm"] [data-testid="stColumn"]:first-child { flex: 1 1 auto !important; width: auto !important; }
    [data-testid="stForm"] [data-testid="stColumn"]:last-child { flex: 0 0 44px !important; width: 44px !important; }
    [data-testid="stForm"] [data-testid="stTextInputRootElement"],
    [data-testid="stForm"] [data-baseweb="input"],
    [data-testid="stForm"] [data-baseweb="base-input"],
    [data-testid="stForm"] input {
        background: transparent !important;
        border: none !important;
        box-shadow: none !important;
        outline: none !important;
    }
    [data-testid="stForm"] input {
        color: #1B2430 !important;
        font-size: 1rem !important;
        padding: 12px 4px !important;
    }
    [data-testid="stForm"] input::placeholder { color: #8C97A5 !important; }
    [data-testid="stForm"] [data-testid="InputInstructions"] { display: none !important; }
    [data-testid="stForm"] button {
        background-color: #0F2A4A !important;
        border: 1px solid #0F2A4A !important;
        border-radius: 50% !important;
        width: 44px !important;
        height: 44px !important;
        min-height: 44px !important;
        padding: 0 !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        box-shadow: none !important;
        transform: none !important;
    }
    [data-testid="stForm"] button, [data-testid="stForm"] button * { color: #F7F4EE !important; font-size: 1rem !important; }
    [data-testid="stForm"] button:hover { background-color: #B08D57 !important; border-color: #B08D57 !important; }

    /* ---------- Suggestion rows under the search bar (like ChatGPT) ---------- */
    .st-key-suggestions {
        max-width: 760px;
        margin: 18px auto 0 auto;
        gap: 0 !important;
    }
    .st-key-suggestions [data-testid="stButton"] button[data-testid="stBaseButton-secondary"] {
        background-color: transparent !important;
        border: none !important;
        border-bottom: 1px solid #F0F2F5 !important;
        border-radius: 0 !important;
        box-shadow: none !important;
        min-height: 48px !important;
        padding: 10px 14px !important;
        transform: none !important;
    }
    .st-key-suggestions [data-testid="stButton"] button[data-testid="stBaseButton-secondary"]:hover {
        background-color: #F7F4EE !important;
        border-bottom-color: #F0F2F5 !important;
        box-shadow: none !important;
        transform: none !important;
        border-radius: 10px !important;
    }
    .st-key-suggestions [data-testid="stButton"] button p {
        font-size: 0.95rem !important;
        font-weight: 500 !important;
    }
    .st-key-suggestions [data-testid="stButton"] button span[data-testid="stIconMaterial"] {
        color: #8C7B65 !important;
        margin-right: 6px;
    }

    /* ---------- Slim brand bar (after the chat has started) ---------- */
    .chat-topbar {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 4px 0 14px 0;
        margin-bottom: 14px;
        border-bottom: 1px solid #E3E7ED;
    }
    .topbar-mark {
        width: 28px;
        height: 28px;
        border-radius: 8px;
        background: #0F2A4A;
        border: 1px solid #B08D57;
        color: #FFFFFF !important;
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-weight: 700;
        font-size: 0.95rem;
        display: flex;
        align-items: center;
        justify-content: center;
    }
    .topbar-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.3rem;
        font-weight: 700;
        color: #0F2A4A !important;
    }
    .topbar-sub { color: #8C7B65 !important; font-size: 0.78rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; }

    /* ---------- Phones (about 390px wide) ---------- */
    @media (max-width: 700px) {
        [data-testid="stMainBlockContainer"], [data-testid="stMain"] .block-container {
            padding: 1.2rem 0.9rem 7rem 0.9rem !important;
        }
        .hero-card { flex-direction: column; padding: 20px 20px; }
        .hero-right { justify-content: flex-start; }
        .hero-card .hero-title { font-size: 1.9rem !important; }
        .empty-state { margin-top: 6vh; }
        .empty-state .greet-line1, .empty-state .greet-line2 { font-size: 1.9rem; }
        [data-testid="stChatMessage"] { max-width: 96% !important; }
    }
    /* ---------- Logo (replaces PT monogram) ---------- */
    .brand-logo { width: 46px; height: 46px; object-fit: contain; flex-shrink: 0; }
    .topbar-logo { width: 34px; height: 34px; object-fit: contain; }
    [data-testid="stChatMessageAvatarAssistant"] {
        background: transparent !important;
        width: 44px !important;
        height: 44px !important;
    }
    [data-testid="stChatMessageAvatarAssistant"] img { object-fit: contain !important; }
    [data-testid="stExpander"] { max-width: 85%; }
    /* ---------- "Checking availability..." sirf text, bubble/loader ke baghair ---------- */
    [data-testid="stSpinner"] { display: none !important; }
    .thinking-text {
        color: #6B7685;
        font-size: 0.95rem;
        padding: 6px 4px;
        animation: thinkpulse 1.4s ease-in-out infinite;
    }
    @keyframes thinkpulse { 0%, 100% { opacity: 0.45; } 50% { opacity: 1; } }
    /* ---------- Booking Confirmed card ---------- */
    .confirm-card {
        background: #FFFFFF;
        border: 1px solid #CDE7DB;
        border-left: 4px solid #2E7D5B;
        border-radius: 12px;
        padding: 14px 18px;
        margin-top: 12px;
        box-shadow: 0 4px 16px rgba(46, 125, 91, 0.08);
    }
    .confirm-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
    .confirm-check {
        width: 26px; height: 26px; border-radius: 50%;
        background: #2E7D5B; color: #FFFFFF !important;
        display: flex; align-items: center; justify-content: center;
        font-size: 0.9rem; font-weight: 700;
    }
    .confirm-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.35rem; font-weight: 700; color: #0F2A4A !important;
    }
    .confirm-row { display: flex; gap: 12px; padding: 5px 0; border-top: 1px solid #F0F2F5; font-size: 0.9rem; }
    .confirm-label { width: 90px; color: #6B7685 !important; font-weight: 600; flex-shrink: 0; }
    .confirm-value { color: #1B2430 !important; font-weight: 500; }
    .confirm-foot { margin-top: 8px; color: #2E7D5B !important; font-size: 0.85rem; font-weight: 600; }
    .confirm-card-resched {
        border-color: #C7D7EA !important;
        border-left: 4px solid #1D4ED8 !important;
        box-shadow: 0 4px 16px rgba(29, 78, 216, 0.08) !important;
    }
    .confirm-card-resched .confirm-check { background: #1D4ED8 !important; }
    .confirm-card-resched .confirm-foot { color: #1D4ED8 !important; }
    .confirm-card-cancel {
        border-color: #F3C9C6 !important;
        border-left: 4px solid #B4443A !important;
        box-shadow: 0 4px 16px rgba(180, 68, 58, 0.08) !important;
    }
    .confirm-card-cancel .confirm-check { background: #B4443A !important; }
    .confirm-card-cancel .confirm-foot { color: #B4443A !important; }
    /* ---------- Pending customer confirmation card (sample layout) ---------- */
    .pending-card {
        background: #FFFFFF;
        border: 1px solid #E3E7ED;
        border-left: 4px solid #0F514C;
        border-radius: 12px;
        padding: 16px 20px;
        margin: 8px 0 12px 0;
        box-shadow: 0 4px 14px rgba(15, 42, 74, 0.06);
    }
    .pending-card-resched { border-left-color: #1D4ED8 !important; }
    .pending-card-cancel { border-left-color: #B4443A !important; }
    .pending-top {
        display: flex; align-items: center; justify-content: space-between;
        gap: 12px; margin-bottom: 12px;
    }
    .pending-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.38rem; font-weight: 700; color: #0F514C !important;
    }
    .pending-card-resched .pending-title { color: #1D4ED8 !important; }
    .pending-card-cancel .pending-title { color: #B4443A !important; }
    .pending-pill {
        background: #F6D5B8; color: #7C2D12 !important;
        font-size: 0.72rem; font-weight: 700; letter-spacing: 0.04em;
        padding: 3px 10px; border-radius: 6px; text-transform: uppercase;
    }
    .pending-pill-processing {
        background: #DBEAFE; color: #1E40AF !important;
    }
    .pending-status {
        margin-top: 10px; padding: 8px 12px; border-radius: 8px;
        background: #F8FAFC; border: 1px solid #E2E8F0;
        color: #0F2A4A !important; font-size: 0.88rem; font-weight: 600;
    }
    .pending-row {
        display: flex; justify-content: space-between; align-items: center;
        gap: 16px; padding: 6px 0; font-size: 0.92rem;
    }
    .pending-label { color: #6B7685 !important; font-weight: 500; }
    .pending-val { color: #1B2430 !important; font-weight: 700; text-align: right; }
    .pending-divider { border-top: 1px solid #E5E7EB; margin: 10px 0 8px 0; }
    /* ---------- confirm-card spacing fix: card bubble ke kinare se na chipke ---------- */
    .confirm-card {
        display: flow-root;
        box-sizing: border-box;
        margin: 16px 0 8px 0 !important;
    }
    [data-testid="stChatMessage"]:has(.confirm-card) {
        padding-bottom: 26px !important;
        overflow: visible !important;
    }
    [data-testid="stChatMessage"]:has(.confirm-card) [data-testid="stMarkdownContainer"] {
        overflow: visible !important;
    }

    /* ---------- Buyer property cards & owner listing form (Prime Time theme) ---------- */
    [data-testid="stElementContainer"]:has(.pt-buyer-card-marker) {
        display: none !important;
        margin: 0 !important;
        padding: 0 !important;
    }
    /* Streamlit 1.67 renders st.container(border=True) as stVerticalBlock inside stLayoutWrapper */
    [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) {
        align-items: stretch !important;
    }
    [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) > [data-testid="stColumn"] {
        display: flex !important;
        flex-direction: column !important;
        align-self: stretch !important;
    }
    [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) > [data-testid="stColumn"]:has(.pt-buyer-card-marker) > [data-testid="stVerticalBlock"],
    [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) > [data-testid="stColumn"]:has(.pt-buyer-card-marker) > [data-testid="stVerticalBlock"] > [data-testid="stLayoutWrapper"]:has(.pt-buyer-card-marker) {
        flex: 1 1 auto !important;
        height: 100% !important;
        display: flex !important;
        flex-direction: column !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) {
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-top: 3px solid #B08D57 !important;
        border-radius: 14px !important;
        padding: 12px 14px 14px 14px !important;
        margin: 6px 0 !important;
        overflow: hidden !important;
        box-shadow: 0 4px 16px rgba(15, 42, 74, 0.06) !important;
        flex: 1 1 auto !important;
        height: 100% !important;
        display: flex !important;
        flex-direction: column !important;
        gap: 0.5rem !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) [data-testid="stMarkdownContainer"] {
        width: 100% !important;
    }
    @media (min-width: 701px) {
        body:has(section[data-testid="stSidebar"][aria-expanded="false"]) [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) {
            width: min(1200px, calc(100vw - 5.5rem)) !important;
            max-width: none !important;
            margin-left: 50% !important;
            transform: translateX(-50%) !important;
        }
        body:has(section[data-testid="stSidebar"][aria-expanded="true"]) [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) {
            width: min(1200px, calc(100vw - 21rem)) !important;
            max-width: none !important;
            margin-left: 50% !important;
            transform: translateX(-50%) !important;
        }
        [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) {
            width: 100% !important;
            max-width: 100% !important;
            margin-left: 0 !important;
            transform: none !important;
        }
    }
    [data-testid="stVerticalBlockBorderWrapper"]:has(.pt-listing-form-marker) {
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-top: 4px solid #0F2A4A !important;
        border-radius: 12px !important;
        padding: 18px 20px !important;
        margin: 14px 0 18px 0 !important;
        box-shadow: 0 6px 22px rgba(15, 42, 74, 0.07) !important;
    }
    .pt-listing-form-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.55rem;
        font-weight: 700;
        color: #0F2A4A;
        margin-bottom: 2px;
    }
    .pt-listing-form-sub {
        color: #6B7685;
        font-size: 0.88rem;
        margin-bottom: 12px;
    }
    .pt-card-media-box {
        position: relative;
        width: 100%;
        aspect-ratio: 4 / 3;
        overflow: hidden;
        background: #F7F4EE;
        margin: 0 0 4px 0;
        border-radius: 10px;
    }
    .pt-card-media-img {
        width: 100% !important;
        height: 100% !important;
        max-width: none !important;
        object-fit: cover !important;
        object-position: center !important;
        display: block !important;
    }
    .pt-card-photo-count {
        position: absolute;
        bottom: 10px;
        right: 10px;
        background: rgba(15, 42, 74, 0.84);
        color: #FFFFFF;
        font-size: 0.74rem;
        font-weight: 600;
        padding: 4px 10px;
        border-radius: 8px;
        backdrop-filter: blur(2px);
    }
    .pt-card-meta-block {
        min-height: 102px;
        padding: 0;
    }
    .pt-card-price {
        font-family: 'Inter', sans-serif;
        font-size: 1.18rem;
        font-weight: 800;
        color: #0F2A4A;
        line-height: 1.25;
        margin: 10px 0 4px 0;
    }
    .pt-card-subline {
        font-size: 0.85rem;
        color: #4A5568;
        font-weight: 500;
        margin-bottom: 8px;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .pt-card-specs {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin-bottom: 8px;
    }
    .pt-spec-pill {
        background: #F7F4EE;
        border: 1px solid #E3E7ED;
        color: #1B2430;
        font-size: 0.77rem;
        font-weight: 600;
        padding: 3px 8px;
        border-radius: 7px;
    }
    .pt-photo-placeholder {
        background: #F7F4EE;
        border: 1px solid #E3E7ED;
        border-radius: 10px;
        width: 100%;
        aspect-ratio: 4 / 3;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        text-align: center;
        padding: 16px;
        color: #0F2A4A;
        font-size: 0.92rem;
        font-weight: 600;
        margin: 0 0 4px 0;
        box-sizing: border-box;
    }
    [data-testid="stElementContainer"]:has(.pt-hidden-btn-marker) {
        display: none !important;
        margin: 0 !important;
        padding: 0 !important;
    }
    [data-testid="stElementContainer"]:has(.pt-hidden-btn-marker) + [data-testid="stElementContainer"],
    [data-testid="stElementContainer"][class*="st-key-view_photos_placeholder_"] {
        visibility: hidden !important;
        pointer-events: none !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) button {
        min-height: 40px !important;
        height: auto !important;
        padding: 6px 10px !important;
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: clip !important;
        word-break: normal !important;
        line-height: 1.25 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) button [data-testid="stMarkdownContainer"],
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) button p,
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) button span {
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: clip !important;
        word-break: normal !important;
        line-height: 1.25 !important;
        margin: 0 !important;
    }
    [data-testid="stElementContainer"]:has(.pt-zameen-wrap) {
        margin-top: auto !important;
    }
    .pt-zameen-wrap {
        text-align: center;
        margin-top: 4px;
        padding: 0;
        min-height: 22px;
    }
    .pt-zameen-placeholder {
        visibility: hidden !important;
        pointer-events: none !important;
        user-select: none !important;
    }
    .pt-zameen-link {
        color: #8A6A3B !important;
        font-size: 0.82rem !important;
        font-weight: 600 !important;
        text-decoration: none !important;
        border-bottom: 1px solid rgba(176, 141, 87, 0.45);
        padding-bottom: 1px;
    }
    .pt-zameen-link:hover {
        color: #0F2A4A !important;
        border-bottom-color: #0F2A4A;
    }
    .pt-carousel-dots {
        display: flex;
        justify-content: center;
        align-items: center;
        gap: 7px;
        margin: 8px 0 12px 0;
    }
    .pt-dot {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: #CBD5E1;
        display: inline-block;
    }
    .pt-dot-active {
        background: #0F2A4A;
        width: 9px;
        height: 9px;
    }
    @media (max-width: 700px) {
        [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) {
            flex-direction: column !important;
            width: 100% !important;
            max-width: 100% !important;
            margin-left: 0 !important;
            transform: none !important;
            gap: 10px !important;
        }
        [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker) > [data-testid="stColumn"] {
            width: 100% !important;
            flex: 1 1 100% !important;
            min-width: 0 !important;
        }
        [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) > [data-testid="stColumn"]:has(.pt-buyer-card-marker) > [data-testid="stVerticalBlock"],
        [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(.pt-buyer-card-marker):not(:has([data-testid="stHorizontalBlock"])) > [data-testid="stColumn"]:has(.pt-buyer-card-marker) > [data-testid="stVerticalBlock"] > [data-testid="stLayoutWrapper"]:has(.pt-buyer-card-marker),
        [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker) {
            height: auto !important;
            flex: none !important;
        }
        [data-testid="stElementContainer"]:has(.pt-hidden-btn-marker) + [data-testid="stElementContainer"],
        [data-testid="stElementContainer"][class*="st-key-view_photos_placeholder_"],
        [data-testid="stElementContainer"]:has(.pt-zameen-placeholder) {
            display: none !important;
        }
        .pt-card-meta-block { min-height: auto; }
        .pt-card-price { font-size: 1.06rem; }
    }

    /* ---------- Gallery st.dialog (Prime Time theme) ---------- */
    .pt-dialog-header {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.45rem;
        font-weight: 700;
        color: #0F2A4A;
        line-height: 1.2;
        margin-bottom: 10px;
    }
    .pt-dialog-main-img {
        width: 100%;
        height: 410px;
        object-fit: contain;
        background: #0B1F36;
        border-radius: 12px;
        display: block;
    }
    .pt-dialog-main-img-full {
        width: 100%;
        height: 72vh;
        object-fit: contain;
        background: #0B1F36;
        border-radius: 12px;
        display: block;
    }
    .pt-dialog-counter {
        text-align: center;
        font-size: 0.9rem;
        font-weight: 700;
        color: #0F2A4A;
        margin: 8px 0 10px 0;
    }
    .pt-thumb-frame {
        border-radius: 8px;
        overflow: hidden;
        border: 2px solid #E3E7ED;
        margin-bottom: 4px;
        background: #F7F4EE;
    }
    .pt-thumb-frame-active {
        border: 2.5px solid #B08D57 !important;
        box-shadow: 0 0 0 2px rgba(176, 141, 87, 0.22);
    }
    .pt-thumb-img {
        width: 100%;
        height: 58px;
        object-fit: cover;
        display: block;
    }
    .st-key-gal_fs_toggle {
        margin-top: -46px !important;
        margin-right: 10px !important;
        position: relative !important;
        z-index: 10 !important;
        display: flex !important;
        justify-content: flex-end !important;
    }
    .st-key-gal_fs_toggle button {
        background: rgba(15, 42, 74, 0.85) !important;
        color: #FFFFFF !important;
        border: 1px solid rgba(176, 141, 87, 0.7) !important;
        border-radius: 8px !important;
        min-height: 34px !important;
        padding: 4px 10px !important;
        font-weight: 700 !important;
    }
    .st-key-gal_fs_toggle button:hover {
        background: #B08D57 !important;
        border-color: #B08D57 !important;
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


def format_viewing_readable(value: Any) -> str:
    """Convert '2026-11-25 19:00' to 'Wed 25 Nov 2026, 7:00 PM' (other text is returned as is)."""
    text = str(value).strip()
    try:
        d = datetime.strptime(text, "%Y-%m-%d %H:%M")
        return f"{d.strftime('%a')} {d.day} {d.strftime('%b %Y')}, {format_time_12h(d.strftime('%H:%M'))}"
    except Exception:
        return text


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
    """Returns formatted free slots for active agents (sorted by agent, then clock time)."""
    try:
        active_lower = {n.lower() for n in agent.active_agent_names()}
        slots = load_slots()
        target_date = date_str or datetime.now().strftime("%Y-%m-%d")
        matched = []
        for s in slots:
            if (
                s.get("date") == target_date
                and str(s.get("status", "")).strip().lower() == "free"
                and str(s.get("agent_name", "")).strip().lower() in active_lower
            ):
                matched.append({
                    "agent": s.get("agent_name", ""),
                    "date": format_date_readable(s.get("date", "")),
                    "time": format_time_12h(s.get("time", "")),
                    "sort_time": str(s.get("time", "")),
                    "status": "Free",
                })
        # Sort by agent name, then by 24-hour time so 2:00 PM comes after 10:00 AM
        matched.sort(key=lambda x: (x["agent"], x["sort_time"]))
        return matched
    except Exception:
        return []


# ==============================================================================
# Session State Initialization
# ==============================================================================

def _is_owner_listing_turn(
    user_text: str,
    assistant_text: str,
    tools: List[Dict[str, Any]],
) -> bool:
    """Detect whether an assistant turn responded to an owner wanting to list/sell/rent out a property."""
    if tools:
        return False
    u = str(user_text or "").strip().lower()
    a = str(assistant_text or "").strip().lower()
    if "list my property" in a:
        return True
    eng_owner = any(
        p in u
        for p in (
            "list my property",
            "list a property",
            "sell my ",
            "selling my ",
            "rent out my ",
            "let out my ",
            "post my property",
            "submit my property",
        )
    )
    ur_owner = any(tok in u for tok in ("apna ", "apni ", "apne ", "meri property", "mera flat", "mera ghar", "mera plot")) and any(
        v in u for v in ("bechn", "sale", "rent", "kiray", "lagwan", "lagan", "daln", "list")
    )
    return eng_owner or ur_owner


def _rebuild_search_tool_result(args: Dict[str, Any], t_status: str, t_summary: str) -> Dict[str, Any]:
    """Re-hydrate search_properties results from properties.csv on ?chat= page refresh."""
    if t_status == "success":
        try:
            call_args: Dict[str, Any] = {}
            for k in ("area", "type", "listing", "property_id"):
                if args.get(k):
                    call_args[k] = args[k]
            if args.get("max_budget"):
                call_args["max_budget"] = int(float(str(args["max_budget"]).replace(",", "").strip()))
            fresh = agent.search_properties(**call_args)
            if isinstance(fresh, dict):
                return fresh
        except Exception:
            pass
    return {"status": t_status, "message": t_summary}


def _rebuild_messages_and_contents(saved_chat: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[types.Content]]:
    """Reconstruct UI messages and Gemini Content turns from a saved chat_logs JSON."""
    ui_msgs: List[Dict[str, Any]] = []
    contents: List[types.Content] = []
    last_user_text = ""
    for m in saved_chat.get("messages") or []:
        role = "user" if m.get("role") == "user" else "assistant"
        text = str(m.get("content", ""))
        if role == "user":
            last_user_text = text
        rebuilt_tools = []
        for t in (m.get("tools") or []):
            t_name = str(t.get("name", ""))
            t_args = t.get("args") or {}
            t_status = str(t.get("status", ""))
            t_summary = str(t.get("summary", ""))
            _rehydrate_fn = globals().get("_rebuild_search_tool_result")
            res_obj = (
                _rehydrate_fn(t_args, t_status, t_summary)
                if (t_name == "search_properties" and callable(_rehydrate_fn))
                else {"status": t_status, "message": t_summary}
            )
            rebuilt_tools.append({
                "name": t_name,
                "args": t_args,
                "summary": t_summary,
                "result": res_obj,
            })
        _owner_fn = globals().get("_is_owner_listing_turn")
        show_list_btn = bool(
            role == "assistant"
            and not bool(m.get("error"))
            and not rebuilt_tools
            and (
                _owner_fn(last_user_text, text, rebuilt_tools)
                if callable(_owner_fn)
                else ("list my property" in text.lower())
            )
        )
        rebuilt_booking_success = None
        for rt in rebuilt_tools:
            if rt["name"] == "book_viewing" and (rt.get("result") or {}).get("status") == "success":
                rebuilt_booking_success = rt.get("summary") or "Booking confirmed"
                break
        is_staged_msg = bool(
            role == "assistant"
            and text.startswith("Please review the details below and click Confirm to ")
        )
        ui_msgs.append({
            "role": role,
            "content": text,
            "error": bool(m.get("error")),
            "tools": rebuilt_tools,
            "show_list_property_btn": show_list_btn,
            "booking_success": rebuilt_booking_success,
            "is_staged": is_staged_msg,
        })
        if text and not bool(m.get("error")):
            g_role = "user" if role == "user" else "model"
            contents.append(types.Content(role=g_role, parts=[types.Part.from_text(text=guards.redact(text))]))
    while contents and contents[0].role != "user":
        contents.pop(0)
    return ui_msgs, contents


def _stable_action_key(chat_id: str, name: str, args: Dict[str, Any]) -> str:
    """Deterministic fallback action key for checkpoints missing an explicit action_key."""
    blob = json.dumps(
        {"chat_id": str(chat_id or ""), "name": str(name or ""), "args": dict(args or {})},
        sort_keys=True,
        ensure_ascii=True,
    )
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]
    return f"act-{digest}"


def _serialize_pending_checkpoint(
    status: str,
    act: Dict[str, Any],
    function_calls: Optional[List[Any]] = None,
    tool_result: Optional[Dict[str, Any]] = None,
    model_content: Any = None,
) -> Dict[str, Any]:
    """Convert pending confirmation state into a JSON-serializable checkpoint dict."""
    serialized_other: List[Dict[str, Any]] = []
    for p in act.get("other_parts") or []:
        if isinstance(p, dict) and p.get("name"):
            serialized_other.append({"name": str(p["name"]), "response": dict(p.get("response") or {})})
        else:
            fr = getattr(p, "function_response", None)
            if fr is not None and getattr(fr, "name", None):
                serialized_other.append({"name": str(fr.name), "response": dict(fr.response or {})})

    if function_calls is not None:
        serialized_fc = [
            {"name": str(fc.name), "args": dict(getattr(fc, "args", None) or {})}
            for fc in function_calls
            if getattr(fc, "name", None)
        ]
    else:
        serialized_fc = [
            {"name": str(fc["name"]), "args": dict(fc.get("args") or {})}
            for fc in (act.get("pending_fc") or [])
            if isinstance(fc, dict) and fc.get("name")
        ]

    dumped_model_content = None
    if model_content is not None and hasattr(model_content, "model_dump"):
        try:
            dumped_model_content = model_content.model_dump(mode="json", exclude_none=True)
        except Exception:
            dumped_model_content = None
    elif isinstance(act.get("model_content"), dict):
        dumped_model_content = act.get("model_content")

    return {
        "status": str(status),
        "pending_action": {
            "action_key": str(act.get("action_key") or "").strip(),
            "name": str(act.get("name", "")),
            "args": dict(act.get("args") or {}),
            "summary": str(act.get("summary", "")),
            "prior_recorded": list(act.get("prior_recorded") or []),
            "other_parts": serialized_other,
            "pending_fc": serialized_fc,
            "model_content": dumped_model_content,
        },
        "tool_result": dict(tool_result) if isinstance(tool_result, dict) else None,
        "updated_at": time.time(),
    }


def _deserialize_pending_action(
    checkpoint: Dict[str, Any],
    chat_id: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[types.Content], Optional[Dict[str, Any]]]:
    """Rebuild pending_action (including stable action_key), Content, and saved tool_result."""
    if not isinstance(checkpoint, dict):
        return None, None, None
    pa = checkpoint.get("pending_action")
    if not isinstance(pa, dict) or not pa.get("name"):
        return None, None, None

    other_parts: List[types.Part] = []
    for item in pa.get("other_parts") or []:
        if isinstance(item, dict) and item.get("name"):
            other_parts.append(
                types.Part.from_function_response(
                    name=str(item["name"]),
                    response=dict(item.get("response") or {}),
                )
            )

    fc_list = [
        {"name": str(fc["name"]), "args": dict(fc.get("args") or {})}
        for fc in (pa.get("pending_fc") or [])
        if isinstance(fc, dict) and fc.get("name")
    ]
    raw_mc = pa.get("model_content")
    fc_content: Optional[types.Content] = None
    if isinstance(raw_mc, dict):
        try:
            fc_content = types.Content.model_validate(raw_mc)
        except Exception:
            fc_content = None
    # Never synthesize an unsigned function_call if original model_content was absent:
    # Gemini 3 rejects synthetic functionCall parts without thought_signature.

    action_key = str(pa.get("action_key") or "").strip() or _stable_action_key(
        chat_id, str(pa["name"]), dict(pa.get("args") or {})
    )
    restored_act: Dict[str, Any] = {
        "action_key": action_key,
        "name": str(pa["name"]),
        "args": dict(pa.get("args") or {}),
        "summary": str(pa.get("summary", "")),
        "other_parts": other_parts,
        "prior_recorded": list(pa.get("prior_recorded") or []),
        "pending_fc": fc_list,
        "model_content": raw_mc if isinstance(raw_mc, dict) else None,
    }
    res = checkpoint.get("tool_result")
    return restored_act, fc_content, (dict(res) if isinstance(res, dict) else None)


def _execute_ui_action_once(
    act: Dict[str, Any],
    submitting_mode: str,
    uid: str,
    check_identity_fn: Any,
    log_event_fn: Any,
    tool_lookup_fn: Any,
    chat_id: str = "",
) -> Dict[str, Any]:
    """Execute Confirm or Cancel at most once per pending action via durable.run_once."""
    t_name = str(act.get("name", ""))
    t_args = dict(act.get("args") or {})
    action_key = str(act.get("action_key") or "").strip() or _stable_action_key(
        chat_id, t_name, t_args
    )

    def _run_once_inner() -> Dict[str, Any]:
        if submitting_mode == "confirm":
            ok_id, id_reply = check_identity_fn(uid, t_name, t_args)
            if not ok_id:
                log_event_fn("streamlit", uid, "identity_check", "blocked", t_name)
                raw: Dict[str, Any] = {"status": "error", "message": id_reply}
            else:
                tool_fn = tool_lookup_fn(t_name)
                raw = tool_fn(**t_args) if tool_fn else {"status": "error", "message": "Tool not found"}
        else:
            raw = {
                "status": "cancelled",
                "message": "Customer cancelled this request before confirmation. No records were modified.",
            }
        # Wrap both completed Confirm ("success") and Cancel ("cancelled") so durable.run_once
        # caches either decision for this pending card without caching transient errors.
        if isinstance(raw, dict) and raw.get("status") in ("success", "cancelled"):
            return {"status": "success", "payload": raw}
        return raw if isinstance(raw, dict) else {"status": "error", "message": str(raw)}

    wrapped = durable.run_once(f"ui:{action_key}", _run_once_inner, ttl_seconds=3600)
    if isinstance(wrapped, dict) and isinstance(wrapped.get("payload"), dict):
        return dict(wrapped["payload"])
    return dict(wrapped) if isinstance(wrapped, dict) else {"status": "error", "message": str(wrapped)}


if "messages" not in st.session_state:
    st.session_state.messages = []

if "gemini_contents" not in st.session_state:
    st.session_state.gemini_contents = []

if "pending_action" not in st.session_state:
    st.session_state.pending_action = None

if "pending_submitting" not in st.session_state:
    st.session_state.pending_submitting = None

if "pending_checkpoint" not in st.session_state:
    st.session_state.pending_checkpoint = None

if "pending_resume_checkpoint" not in st.session_state:
    st.session_state.pending_resume_checkpoint = None

if "active_card_selection" not in st.session_state:
    st.session_state.active_card_selection = None

if "guard_user_id" not in st.session_state:
    st.session_state.guard_user_id = str(uuid.uuid4())

# Every chat gets its own id (CH-XXXXXX) so the admin console can show one person's chat on its own
if "chat_id" not in st.session_state:
    st.session_state.chat_id = None
    st.session_state.chat_started_at = ""

if "session_bootstrapped" not in st.session_state:
    st.session_state.session_bootstrapped = True
    try:
        qp_chat = str(st.query_params.get("chat", "") or "").strip()
    except Exception:
        qp_chat = ""
    if qp_chat:
        saved_chat = load_chat(qp_chat)
        if saved_chat:
            restored_msgs, restored_contents = _rebuild_messages_and_contents(saved_chat)
            st.session_state.chat_id = qp_chat
            st.session_state.chat_started_at = str(saved_chat.get("started_at", ""))
            st.session_state.messages = restored_msgs
            st.session_state.gemini_contents = restored_contents
            web_meta = durable.load_web_session(qp_chat)
            if web_meta:
                if web_meta.get("guard_user_id"):
                    st.session_state.guard_user_id = str(web_meta["guard_user_id"])
                if web_meta.get("chat_started_at"):
                    st.session_state.chat_started_at = str(web_meta["chat_started_at"])
                cp = web_meta.get("pending_checkpoint")
                if isinstance(cp, dict):
                    cp_status = cp.get("status")
                    if cp_status == "waiting_confirm":
                        restored_act, fc_content, _ = _deserialize_pending_action(cp, chat_id=qp_chat)
                        if restored_act:
                            st.session_state.pending_action = restored_act
                            st.session_state.pending_checkpoint = cp
                            if fc_content is not None:
                                if (
                                    st.session_state.gemini_contents
                                    and getattr(st.session_state.gemini_contents[-1], "role", None) == "model"
                                ):
                                    st.session_state.gemini_contents.pop()
                                st.session_state.gemini_contents.append(fc_content)
                    elif cp_status == "tool_done" and isinstance(cp.get("tool_result"), dict):
                        st.session_state.pending_resume_checkpoint = cp
                        st.session_state.pending_checkpoint = cp
            try:
                saved_sel = durable.load_state("card_selections", qp_chat)
                if isinstance(saved_sel, dict) and saved_sel.get("property_id"):
                    st.session_state.active_card_selection = saved_sel
            except Exception:
                pass


def persist_chat() -> None:
    """Save this chat to chat_logs/ and sync web session metadata for restart resume."""
    if st.session_state.chat_id and st.session_state.messages:
        save_chat(st.session_state.chat_id, st.session_state.chat_started_at, st.session_state.messages)
        try:
            st.query_params["chat"] = st.session_state.chat_id
        except Exception:
            pass
        try:
            durable.save_web_session(
                st.session_state.chat_id,
                st.session_state.guard_user_id,
                st.session_state.chat_started_at,
                [],
                pending_checkpoint=st.session_state.get("pending_checkpoint"),
            )
        except Exception:
            pass
        try:
            sel = st.session_state.get("active_card_selection")
            if isinstance(sel, dict) and sel.get("property_id"):
                durable.save_state("card_selections", st.session_state.chat_id, sel)
            else:
                durable.clear_state("card_selections", st.session_state.chat_id)
        except Exception:
            pass

# Customer confirmation before book / cancel / reschedule (Rule 4) is ON.
st.session_state.rule4_enabled = True

# Text shown in the centered search bar (suggestion buttons fill this)
if "landing_input" not in st.session_state:
    st.session_state.landing_input = ""


def fill_search_bar(prompt_text: str) -> None:
    """Button callback: put the suggestion text into the search bar (does NOT send it)."""
    st.session_state.landing_input = prompt_text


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
        system_instruction=build_system_instruction(allow_owner_listing=True),
        tools=agent_tools,
        temperature=0.2,
    )


# ==============================================================================
# Agent Execution Engine (Preserving 100% Backend & Multi-turn Tool Logic)
# ==============================================================================


# ---- Customer ko dikhne wala status text (sirf display, agent logic se koi talluq nahi) ----
_status_slot = None  # queued block isko set karta hai; Approve/Decline par None rehta hai


def set_status(text: str) -> None:
    """Status text badlo. Agar status slot na ho ya kuch bhi fail ho to chupchap ignore."""
    if _status_slot is None:
        return
    try:
        _status_slot.markdown(
            f'<div class="thinking-text">{html_lib.escape(text)}</div>',
            unsafe_allow_html=True,
        )
    except Exception:
        pass


def status_for_tool(name: str, args: Dict[str, Any]) -> str:
    """Customer-friendly text: agent abhi kya kar raha hai (tool ka technical naam nahi dikhate)."""
    try:
        if name == "search_properties":
            if args.get("property_id"):
                return f"Checking Property {args['property_id']}..."
            if args.get("area"):
                return f"Searching properties in {args['area']}..."
            return "Searching properties..."
        if name == "find_free_slots":
            if args.get("date"):
                return f"Checking viewing slots for {format_date_readable(args['date'])}..."
            return "Checking viewing slots..."
        if name == "book_viewing":
            return "Preparing your viewing request..."
        if name == "cancel_viewing":
            return "Looking for your booking..."
        if name == "reschedule_viewing":
            return "Checking the new time..."
    except Exception:
        pass
    return "Checking availability..."


MUTATING_TOOLS = {"book_viewing", "cancel_viewing", "reschedule_viewing"}


def render_action_card(msg: Dict[str, Any]) -> None:
    """Render Booking Confirmed, Viewing Rescheduled, or Viewing Cancelled summary cards."""
    try:
        tools = msg.get("tools", []) or []
        rendered_any = False

        for t in tools:
            name = t.get("name")
            args = t.get("args", {}) or {}
            res = t.get("result") or {}
            if res.get("status") != "success":
                continue

            if name == "book_viewing":
                prop = res.get("property_details") or {}
                bid = res.get("booking_id")
                if not bid:
                    m_bid = re.search(r"\b(PT-[A-Z0-9]{6})\b", str(res.get("message", "")))
                    if m_bid:
                        bid = m_bid.group(1)
                rows = []
                if bid:
                    rows.append(("Booking ID", bid))
                rows.extend([
                    ("Name", args.get("customer_name", "")),
                    ("Property", f"Property {args.get('property_id', '')}"),
                ])
                if prop:
                    detail = (
                        f"{prop.get('area', '')} - {prop.get('bedrooms', '')} Bed "
                        f"{str(prop.get('type', '')).title()} ({str(prop.get('listing', '')).title()})"
                    )
                    rows.append(("Details", detail))
                rows.append(("When", format_viewing_readable(args.get("viewing_time", ""))))
                agent_name = res.get("agent_name")
                foot = f"Our agent {agent_name} will contact you." if agent_name else "We look forward to seeing you."
                card_cls, icon, title = "confirm-card", "&#10003;", "Booking Confirmed"
            elif name == "reschedule_viewing":
                prop = res.get("property_details") or {}
                bid = res.get("booking_id") or args.get("booking_id", "")
                pid = str(prop.get("property_id") or args.get("property_id") or "").strip()
                if not pid:
                    m_pid = re.search(r"Property ID\s+(\S+)", str(res.get("message", "")))
                    if m_pid:
                        pid = m_pid.group(1).strip(".,")
                rows = [
                    ("Booking ID", bid),
                    ("Name", args.get("customer_name", "")),
                ]
                if pid:
                    rows.append(("Property", f"Property {pid}"))
                if prop:
                    detail = (
                        f"{prop.get('area', '')} - {prop.get('bedrooms', '')} Bed "
                        f"{str(prop.get('type', '')).title()} ({str(prop.get('listing', '')).title()})"
                    )
                    rows.append(("Details", detail))
                rows.append(("New Time", format_viewing_readable(args.get("new_time", ""))))
                agent_name = res.get("agent_name")
                foot = f"Our agent {agent_name} will contact you." if agent_name else "Your viewing schedule has been updated."
                card_cls, icon, title = "confirm-card confirm-card-resched", "&#8635;", "Viewing Rescheduled"
            elif name == "cancel_viewing":
                bid = res.get("booking_id") or args.get("booking_id", "")
                pid = str(args.get("property_id") or "").strip()
                if not pid:
                    m_pid = re.search(r"Property ID\s+(\S+)", str(res.get("message", "")))
                    if m_pid:
                        pid = m_pid.group(1).strip(".,")
                rows = [
                    ("Booking ID", bid),
                    ("Name", args.get("customer_name", "")),
                ]
                if pid:
                    rows.append(("Property", f"Property {pid}"))
                foot = "Your viewing has been cancelled and the slot is freed."
                card_cls, icon, title = "confirm-card confirm-card-cancel", "&#10005;", "Viewing Cancelled"
            else:
                continue

            rows_html = "".join(
                f'<div class="confirm-row"><span class="confirm-label">{html_lib.escape(str(k))}</span>'
                f'<span class="confirm-value">{html_lib.escape(str(v))}</span></div>'
                for k, v in rows if v
            )
            st.markdown(
                f'<div class="{card_cls}">'
                f'<div class="confirm-head"><span class="confirm-check">{icon}</span>'
                f'<span class="confirm-title">{title}</span></div>'
                f'{rows_html}'
                f'<div class="confirm-foot">{html_lib.escape(foot)}</div>'
                '</div>',
                unsafe_allow_html=True,
            )
            rendered_any = True

        if not rendered_any and msg.get("booking_success"):
            st.success(f"Booked: {msg.get('booking_success')}")
    except Exception:
        if msg.get("booking_success"):
            st.success(f"Booked: {msg.get('booking_success')}")


def render_booking_confirmed(msg: Dict[str, Any]) -> None:
    """Backward-compatible alias delegating to render_action_card."""
    render_action_card(msg)


def describe_pending_action(name: str, args: Dict[str, Any]) -> str:
    """Generates clear, concise text for human-in-the-loop review (Rule 4)."""
    cust = args.get("customer_name", "Customer")
    pid = args.get("property_id", "")
    bid = args.get("booking_id", "")
    if name == "book_viewing":
        vtime = format_viewing_readable(args.get("viewing_time", ""))
        return f"Book viewing for **{cust}** on Property **{pid}** at **{vtime}**."
    elif name == "cancel_viewing":
        return f"Cancel scheduled viewing **{bid}** for **{cust}**."
    elif name == "reschedule_viewing":
        ntime = format_viewing_readable(args.get("new_time", ""))
        diff = " (requesting a different agent)" if args.get("different_agent") else ""
        return f"Reschedule viewing **{bid}** for **{cust}** to **{ntime}**{diff}."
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
    uid = st.session_state.guard_user_id

    # Guard input before touching Gemini
    if user_prompt:
        ok_in, blocked_reply, guard_name = guards.check_input(uid, user_prompt)
        if not ok_in:
            guards.log_event("streamlit", uid, guard_name, "blocked", user_prompt)
            st.session_state.messages.append({
                "role": "assistant",
                "content": blocked_reply,
                "tools": [],
            })
            return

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

    # New redacted prompt from user
    if user_prompt:
        redacted_prompt = guards.redact(user_prompt)
        st.session_state.gemini_contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=redacted_prompt)],
            )
        )

    # Resume turn after Rule 4 Confirmation / Cancellation
    if override_tool_result:
        tool_name = override_tool_result["name"]
        tool_args = override_tool_result["args"]
        tool_res = override_tool_result["result"]
        other_parts = override_tool_result.get("other_parts", [])
        prior_recorded = override_tool_result.get("prior_recorded", [])

        if isinstance(tool_res, dict) and tool_res.get("status") != "cancelled":
            locked, _ = guards.note_tool_result(uid, tool_name, tool_res.get("message", ""))
            if locked:
                guards.log_event("streamlit", uid, "lockout", "blocked", tool_name)
            if tool_name == "book_viewing" and tool_res.get("status") == "success":
                guards.note_booking(uid, str(tool_args.get("customer_name", "")))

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
        has_matching_fc = bool(
            st.session_state.gemini_contents
            and getattr(st.session_state.gemini_contents[-1], "role", None) == "model"
            and any(getattr(p, "function_call", None) is not None for p in (getattr(st.session_state.gemini_contents[-1], "parts", None) or []))
        )
        if has_matching_fc:
            st.session_state.gemini_contents.append(
                types.Content(
                    role="tool",
                    parts=all_parts,
                )
            )
        else:
            st.session_state.gemini_contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=f"[Confirmed action {tool_name} result: {tool_res}]")],
                )
            )

    # Multi-turn resolution loop (up to 5 turns per user message)
    max_turns = 5
    turn_idx = 0
    active_chat_id = str(st.session_state.get("chat_id") or "")
    _usage_tok = ai_usage.enter_usage_context("web_chat", active_chat_id)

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
                    usage_source="web_chat",
                    usage_chat_id=active_chat_id,
                )
        except Exception as exc:
            # Rule 5: Fail kindly (print raw error to terminal only, never to customer)
            print(f"[Error] Gemini request failed: {type(exc).__name__}: {exc}")
            err_str = str(exc)
            status_code = getattr(exc, "code", None)
            if status_code in (429, 503) or any(
                ind in err_str for ind in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")
            ):
                msg = "Our assistant service is experiencing high demand. Please try again in a moment."
            elif is_connection_error(exc):
                msg = "The connection to the assistant was interrupted. Please press Try again."
            else:
                msg = "The assistant could not answer right now. Please try again."

            st.session_state.messages.append({
                "role": "assistant",
                "content": msg,
                "tools": turn_tools_recorded,
                "error": True,
                "retry": True,
            })
            ai_usage.exit_usage_context(_usage_tok)
            return

        function_calls = response.function_calls

        if function_calls:
            # Record Gemini's call intent
            # Customer ko dikhao ke agent abhi kya kar raha hai
            _first_fc = function_calls[0]
            set_status(status_for_tool(_first_fc.name, dict(_first_fc.args or {})))
            if response.candidates and response.candidates[0].content:
                st.session_state.gemini_contents.append(response.candidates[0].content)

            # Check if any tool call changes data (Rule 4)
            mutating_fc = None
            for fc in function_calls:
                if fc.name in MUTATING_TOOLS and st.session_state.rule4_enabled:
                    mutating_fc = fc
                    break

            # If Rule 4 applies: run read-only pre-check first; only pause if valid & slot free
            if mutating_fc is not None:
                mut_name = mutating_fc.name
                mut_args = dict(mutating_fc.args or {})
                ok_id, id_reply = guards.check_identity(uid, mut_name, mut_args)
                if not ok_id:
                    guards.log_event("streamlit", uid, "identity_check", "blocked", mut_name)
                    precheck_res = {"status": "error", "message": id_reply}
                else:
                    mut_fn = tool_map.get(mut_name)
                    precheck_res = (
                        mut_fn(**mut_args, dry_run=True)
                        if mut_fn
                        else {"status": "error", "message": "Tool not found"}
                    )
                    if isinstance(precheck_res, dict) and precheck_res.get("status") != "needs_confirmation":
                        locked, _ = guards.note_tool_result(uid, mut_name, precheck_res.get("message", ""))
                        if locked:
                            guards.log_event("streamlit", uid, "lockout", "blocked", mut_name)

                if not (isinstance(precheck_res, dict) and precheck_res.get("status") == "needs_confirmation"):
                    tool_response_parts: List[types.Part] = []
                    for fc in function_calls:
                        fn_name = fc.name
                        fn_args = dict(fc.args or {})
                        if fc == mutating_fc:
                            res = precheck_res
                        else:
                            ok_other, id_other = guards.check_identity(uid, fn_name, fn_args)
                            if not ok_other:
                                guards.log_event("streamlit", uid, "identity_check", "blocked", fn_name)
                                res = {"status": "error", "message": id_other}
                            else:
                                tool_fn = tool_map.get(fn_name)
                                res = tool_fn(**fn_args) if tool_fn else {"status": "error", "message": "Tool not found"}
                                locked, _ = guards.note_tool_result(uid, fn_name, res.get("message", "") if isinstance(res, dict) else "")
                                if locked:
                                    guards.log_event("streamlit", uid, "lockout", "blocked", fn_name)
                        turn_tools_recorded.append({
                            "name": fn_name,
                            "args": fn_args,
                            "summary": format_tool_result(fn_name, res),
                            "result": res,
                        })
                        tool_response_parts.append(
                            types.Part.from_function_response(name=fn_name, response={"result": res})
                        )
                    st.session_state.gemini_contents.append(
                        types.Content(role="tool", parts=tool_response_parts)
                    )
                    continue

                non_mutating_parts: List[types.Part] = []
                for fc in function_calls:
                    if fc == mutating_fc:
                        continue
                    fn_name = fc.name
                    fn_args = dict(fc.args or {})
                    ok_id, id_reply = guards.check_identity(uid, fn_name, fn_args)
                    if not ok_id:
                        guards.log_event("streamlit", uid, "identity_check", "blocked", fn_name)
                        res = {"status": "error", "message": id_reply}
                    else:
                        tool_fn = tool_map.get(fn_name)
                        res = tool_fn(**fn_args) if tool_fn else {"status": "error", "message": "Tool not found"}
                        locked, _ = guards.note_tool_result(uid, fn_name, res.get("message", "") if isinstance(res, dict) else "")
                        if locked:
                            guards.log_event("streamlit", uid, "lockout", "blocked", fn_name)
                    turn_tools_recorded.append({
                        "name": fn_name,
                        "args": fn_args,
                        "summary": format_tool_result(fn_name, res),
                        "result": res,
                    })
                    non_mutating_parts.append(
                        types.Part.from_function_response(name=fn_name, response={"result": res})
                    )

                pending_fc_list = [
                    {"name": fc.name, "args": dict(fc.args or {})}
                    for fc in function_calls
                    if getattr(fc, "name", None)
                ]

                paused_model_content = (
                    response.candidates[0].content
                    if (response.candidates and response.candidates[0].content)
                    else None
                )
                dumped_mc = (
                    paused_model_content.model_dump(mode="json", exclude_none=True)
                    if (paused_model_content is not None and hasattr(paused_model_content, "model_dump"))
                    else None
                )
                st.session_state.pending_action = {
                    "action_key": f"act-{uuid.uuid4().hex[:12]}",
                    "name": mut_name,
                    "args": mut_args,
                    "summary": describe_pending_action(mut_name, mut_args),
                    "other_parts": non_mutating_parts,
                    "prior_recorded": turn_tools_recorded,
                    "pending_fc": pending_fc_list,
                    "model_content": dumped_mc,
                }
                st.session_state.pending_checkpoint = _serialize_pending_checkpoint(
                    "waiting_confirm",
                    st.session_state.pending_action,
                    function_calls=function_calls,
                    model_content=paused_model_content,
                )

                action_label = "book this viewing" if "book" in mut_name else (
                    "cancel this viewing" if "cancel" in mut_name else "reschedule this viewing"
                )
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": f"Please review the details below and click Confirm to {action_label}.",
                    "tools": turn_tools_recorded,
                    "is_staged": True,
                })
                ai_usage.exit_usage_context(_usage_tok)
                return

            # Normal path: execute all function calls directly
            tool_response_parts: List[types.Part] = []
            for fc in function_calls:
                fn_name = fc.name
                fn_args = dict(fc.args or {})
                ok_id, id_reply = guards.check_identity(uid, fn_name, fn_args)
                if not ok_id:
                    guards.log_event("streamlit", uid, "identity_check", "blocked", fn_name)
                    res = {"status": "error", "message": id_reply}
                else:
                    tool_fn = tool_map.get(fn_name)

                    with st.spinner("Checking availability..."):
                        res = tool_fn(**fn_args) if tool_fn else {"status": "error", "message": "Tool not found"}

                    locked, _ = guards.note_tool_result(uid, fn_name, res.get("message", "") if isinstance(res, dict) else "")
                    if locked:
                        guards.log_event("streamlit", uid, "lockout", "blocked", fn_name)
                    if fn_name == "book_viewing" and isinstance(res, dict) and res.get("status") == "success":
                        guards.note_booking(uid, str(fn_args.get("customer_name", "")))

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

            pre_filter = clean_reply(raw_text)
            clean_text = guards.filter_output(pre_filter)
            if clean_text != pre_filter:
                guards.log_event("streamlit", uid, "filter_output", "scrubbed", clean_text)

            # Check if booking succeeded to trigger st.success
            success_badge = None
            for t in turn_tools_recorded:
                if t["name"] == "book_viewing" and t["result"].get("status") == "success":
                    success_badge = t["result"].get("message")
                    break

            last_u = user_prompt or ""
            if not last_u:
                for prev in reversed(st.session_state.messages):
                    if prev.get("role") == "user":
                        last_u = str(prev.get("content", ""))
                        break
            st.session_state.pending_checkpoint = None
            st.session_state.messages.append({
                "role": "assistant",
                "content": clean_text,
                "tools": turn_tools_recorded,
                "booking_success": success_badge,
                "show_list_property_btn": _is_owner_listing_turn(last_u, clean_text, turn_tools_recorded),
            })
            break

    ai_usage.exit_usage_context(_usage_tok)


if st.session_state.get("pending_resume_checkpoint"):
    _cp_resume = st.session_state.pending_resume_checkpoint
    st.session_state.pending_resume_checkpoint = None
    _resumed_act, _resumed_fc, _resumed_res = _deserialize_pending_action(
        _cp_resume, chat_id=str(st.session_state.chat_id or "")
    )
    if _resumed_act and isinstance(_resumed_res, dict):
        if _resumed_fc is not None:
            if (
                st.session_state.gemini_contents
                and getattr(st.session_state.gemini_contents[-1], "role", None) == "model"
            ):
                st.session_state.gemini_contents.pop()
            st.session_state.gemini_contents.append(_resumed_fc)
        run_agent_turn(
            user_prompt=None,
            override_tool_result={
                "name": _resumed_act["name"],
                "args": _resumed_act["args"],
                "result": _resumed_res,
                "other_parts": _resumed_act.get("other_parts", []),
                "prior_recorded": _resumed_act.get("prior_recorded", []),
            },
        )
        persist_chat()
        st.rerun()
    else:
        st.session_state.pending_checkpoint = None
        persist_chat()


# ==============================================================================
# UI Piece 1: Sidebar (st.sidebar)
# ==============================================================================

with st.sidebar:
    # Brand block at top: PT monogram in gold-accented rounded box
    st.markdown(
        f'<div class="brand-block"><img class="brand-logo" src="{LOGO_URI}">'
        '<div><div class="brand-title">Prime Time Properties</div>'
        '<div class="brand-subtitle">Karachi Viewing Assistant</div></div></div>',
        unsafe_allow_html=True,
    )

    # New Chat Button (full width navy, ivory text, gold hover)
    if st.button("New Chat", use_container_width=True, type="primary"):
        if st.session_state.chat_id:
            try:
                durable.save_web_checkpoint(st.session_state.chat_id, None)
                durable.clear_state("card_selections", st.session_state.chat_id)
            except Exception:
                pass
        st.session_state.messages = []
        st.session_state.gemini_contents = []
        st.session_state.pending_action = None
        st.session_state.pending_submitting = None
        st.session_state.pending_checkpoint = None
        st.session_state.pending_resume_checkpoint = None
        st.session_state.active_card_selection = None
        st.session_state.landing_input = ""
        st.session_state.show_list_property_form = False
        st.session_state.listing_submitting = False
        st.session_state.pop("active_gallery_dialog", None)
        st.session_state.pop("gallery_photo_idx", None)
        st.session_state.pop("gallery_fullscreen", None)
        st.session_state.pop("_gallery_last_pid", None)
        st.session_state.chat_id = None
        st.session_state.chat_started_at = ""
        try:
            st.query_params.pop("chat", None)
        except Exception:
            pass
        st.rerun()

    # Staff approval before booking (Rule 4) stays always ON: rule4_enabled is initialised to True above.
    _mcp_status = get_stdio_mcp_status()
    st.caption(f"Desk Server (MCP): {_mcp_status}")



# ==============================================================================
# UI Piece 2: Main Hero
# ==============================================================================

# Icon rail shown only while the sidebar is closed: white strip + "New chat" icon.
# (The "Toggle sidebar" icon is Streamlit's own open-sidebar button, restyled in the CSS above.)
# New chat = reload the page, which starts a fresh conversation.
st.markdown(
    '<div class="rail-bg"></div><a class="rail-newchat" href="./" target="_self" aria-label="New chat"></a>',
    unsafe_allow_html=True,
)

chat_started = len(st.session_state.messages) > 0

# The landing screen is drawn inside this slot so it disappears the moment a message is sent.
landing_slot = st.empty()
landing_prompt: Optional[str] = None

if not chat_started:
    with landing_slot.container():
        # Greeting
        st.markdown(
            '<div class="empty-state">'
            '<div class="greet-line1">Welcome to Prime Time Properties</div>'
            '<div class="greet-line2">How may I help you today?</div>'
            '</div>',
            unsafe_allow_html=True,
        )

        # Centered search bar (a form, so pressing Enter sends it)
        with st.form("landing_form", clear_on_submit=True):
            col_input, col_send = st.columns([12, 1], vertical_alignment="center")
            with col_input:
                st.text_input(
                    "Message",
                    key="landing_input",
                    placeholder="Ask about buying, renting or selling a property...",
                    label_visibility="collapsed",
                )
            with col_send:
                sent = st.form_submit_button("➤", type="primary")

        if sent:
            typed = str(st.session_state.get("landing_input", "")).strip()
            if typed:
                landing_prompt = typed

        # Suggestions under the search bar. Click = fills the search bar, customer then edits and sends.
        with st.container(key="suggestions"):
            for i, (icon, label, prompt_text) in enumerate(SUGGESTIONS):
                st.button(
                    label,
                    key=f"suggestion_{i}",
                    icon=icon,
                    use_container_width=True,
                    on_click=fill_search_bar,
                    args=(prompt_text,),
                )
else:
    # Chat started: slim brand bar instead of the big welcome
    st.markdown(
        '<div class="chat-topbar">'
        '<span class="topbar-title">Prime Time Properties</span>'
        '<span class="topbar-sub">Karachi Viewing Desk</span></div>',
        unsafe_allow_html=True,
    )


# ==============================================================================
# UI Pieces 3, 4, 5, 6: Chat Messages & Tool Log
# ==============================================================================

def _short(text: Any, limit: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool_for_display(t: Dict[str, Any]) -> Tuple[str, str]:
    """
    'What I checked': one friendly line per tool call (display only).
    Returns (text, state) where state is 'ok', 'fail' or 'info'.
    """
    name = str(t.get("name", ""))
    args = t.get("args", {}) or {}
    res = t.get("result", {}) or {}
    status = str(res.get("status", ""))
    state = "ok" if status == "success" else ("fail" if status == "error" else "info")
    try:
        if name == "search_properties":
            if args.get("property_id"):
                head = f"Checked Property {args['property_id']}"
                if status == "error":
                    tail = _short(res.get("message"))
                elif res.get("count", 0):
                    tail = "available"
                elif res.get("booked_matches"):
                    similar = len(res.get("similar_available", []) or [])
                    tail = "already booked" + (f", {similar} similar suggested" if similar else "")
                    state = "info"
                else:
                    tail = "not found"
                    state = "fail"
                return f"{head} → {tail}", state
            bits = [str(args[k]) for k in ("area", "listing", "type") if args.get(k)]
            if args.get("max_budget"):
                try:
                    bits.append(f"under PKR {int(float(args['max_budget'])):,}")
                except Exception:
                    pass
            head = "Searched properties" + (": " + " · ".join(bits) if bits else "")
            tail = _short(res.get("message")) if status == "error" else f"{res.get('count', 0)} available"
            return f"{head} → {tail}", state
        if name == "find_free_slots":
            head = f"Checked viewing slots for {format_date_readable(args.get('date', ''))}"
            if args.get("property_id"):
                head += f" (Property {args['property_id']})"
            if status == "error":
                tail = _short(res.get("message"))
            else:
                n = len(res.get("slots", []) or [])
                tail = f"{n} free slot{'s' if n != 1 else ''}" if n else "no free slots"
            return f"{head} → {tail}", state
        if name == "book_viewing":
            head = f"Booking viewing: Property {args.get('property_id', '')} · {format_viewing_readable(args.get('viewing_time', ''))}"
            tail = "Confirmed" if status == "success" else _short(res.get("message"))
            return f"{head} → {tail}", state
        if name == "cancel_viewing":
            head = f"Cancelling viewing: Booking {args.get('booking_id', '')}"
            tail = "Cancelled" if status == "success" else _short(res.get("message"))
            return f"{head} → {tail}", state
        if name == "reschedule_viewing":
            head = (
                f"Rescheduling viewing: Booking {args.get('booking_id', '')} → "
                f"{format_viewing_readable(args.get('new_time', ''))}"
            )
            tail = "Rescheduled" if status == "success" else _short(res.get("message"))
            return f"{head} → {tail}", state
        if name == "find_my_bookings":
            head = "Looked up bookings" + (f" for {args['customer_name']}" if args.get("customer_name") else "")
            tail = _short(res.get("message")) if status == "error" else f"{res.get('count', 0)} upcoming"
            return f"{head} → {tail}", state
        if name == "search_faq":
            q = _short(args.get("query", ""), limit=50)
            if status == "success" and res.get("results"):
                headings = [
                    str(r.get("heading", "")).strip()
                    for r in (res.get("results") or [])[:2]
                    if r.get("heading")
                ]
                joined = "; ".join(headings) if headings else "matched"
                return f"Searched FAQ: {q} → {joined} (faqs.md)", "ok"
            return f"Searched FAQ: {q} → no matching answer", "info"
        if status == "cancelled":
            return f"{name.replace('_', ' ').capitalize()} → Cancelled before confirmation", "info"
    except Exception:
        pass
    return name.replace("_", " ").capitalize() + (f" → {status}" if status else ""), state


def _collect_buyer_cards(msg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect unique approved property cards returned by search_properties in this turn."""
    cards: List[Dict[str, Any]] = []
    seen_pids: set[str] = set()
    for t in (msg.get("tools") or []):
        if str(t.get("name", "")) != "search_properties":
            continue
        res = t.get("result") or {}
        if not isinstance(res, dict) or res.get("status") != "success":
            continue
        items = list(res.get("properties") or [])
        if not items:
            items = list(res.get("similar_available") or [])
        for p in items:
            if not isinstance(p, dict):
                continue
            if str(p.get("status", "available")).strip().lower() != "available":
                continue
            pid = str(p.get("property_id", "")).strip()
            if pid and pid not in seen_pids:
                seen_pids.add(pid)
                cards.append(p)
    return cards


def _format_card_price(prop: Dict[str, Any]) -> str:
    raw_price = prop.get("price_pkr", "")
    try:
        price_str = f"PKR {int(raw_price):,}"
    except (TypeError, ValueError):
        price_str = f"PKR {raw_price}"
    if str(prop.get("listing", "")).strip().lower() == "rent":
        return f"{price_str} / month"
    return price_str


def _is_valid_zameen_url(url: Any) -> bool:
    """Return True only when url is an https link pointing to zameen.com or a subdomain."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower()
    return parsed.scheme.lower() == "https" and (host == "zameen.com" or host.endswith(".zameen.com"))


def _resolve_property_media(prop: Dict[str, Any]) -> Tuple[str, Optional[str], int]:
    """Return (lookup_id, thumb_path_or_none, photo_count) using existing listings helpers."""
    lid = str(prop.get("listing_id", "")).strip()
    pid = str(prop.get("property_id", "")).strip()
    for candidate_id in (lid, pid):
        if not candidate_id:
            continue
        thumb = listings.get_listing_card_thumb(candidate_id)
        gallery = [gp for gp in listings.get_listing_gallery_photos(candidate_id) if Path(gp).is_file()]
        if thumb and Path(thumb).is_file():
            return candidate_id, thumb, (len(gallery) if gallery else 1)
        if gallery:
            return candidate_id, gallery[0], len(gallery)
    return "", None, 0


def _read_image_data_uri(file_path: str) -> Optional[str]:
    """Read an image file into a base64 data URI for clean object-fit: cover overlays."""
    try:
        p = Path(file_path)
        if not p.is_file():
            return None
        ext = p.suffix.lower()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return None


def _render_single_buyer_card(
    prop: Dict[str, Any],
    msg_idx: int,
    lock_state: Optional[Dict[str, Any]] = None,
) -> None:
    """Render one fixed-height Prime Time property card inside the 3-card horizontal row."""
    pid = str(prop.get("property_id", "")).strip()
    area = str(prop.get("area", "")).strip()
    ptype = str(prop.get("type", "")).strip().lower()
    listing = str(prop.get("listing", "")).strip().lower()
    listing_url = str(prop.get("listing_url", "")).strip()
    lookup_id, thumb_path, photo_count = _resolve_property_media(prop)
    data_uri = _read_image_data_uri(thumb_path) if thumb_path else None
    has_photos = bool(data_uri)
    warn_key = f"book_area_warn_{msg_idx}_{pid}"
    is_group_locked = bool(
        isinstance(lock_state, dict) and lock_state.get("locked_search_idx") == msg_idx
    )
    is_chosen = bool(
        is_group_locked and str(lock_state.get("selected_pid", "")).strip() == pid
    )
    book_btn_label = "Selected" if is_chosen else "Book a Viewing"

    with st.container(border=True):
        st.markdown('<div class="pt-buyer-card-marker"></div>', unsafe_allow_html=True)

        if has_photos and data_uri:
            count_label = f"{photo_count} photo" if photo_count == 1 else f"{photo_count} photos"
            st.markdown(
                '<div class="pt-card-media-box">'
                f'<img class="pt-card-media-img" src="{data_uri}" alt="Property {html_lib.escape(pid)}">'
                f'<span class="pt-card-photo-count">&#128247; {html_lib.escape(count_label)}</span>'
                '</div>',
                unsafe_allow_html=True,
            )
        elif PLACEHOLDER_PHOTO_URI:
            st.markdown(
                '<div class="pt-card-media-box">'
                f'<img class="pt-card-media-img" src="{PLACEHOLDER_PHOTO_URI}" alt="Photos coming soon">'
                '</div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                '<div class="pt-photo-placeholder">'
                '<div>Photos coming soon</div>'
                '</div>',
                unsafe_allow_html=True,
            )

        sub_parts = [f"Property #{pid}"]
        if area:
            sub_parts.append(area)
        if ptype:
            sub_parts.append(ptype.title())
        subline = " · ".join(sub_parts)

        spec_pills: List[str] = []
        size_val = prop.get("size_sqft", "")
        if str(size_val).strip():
            try:
                spec_pills.append(f"{int(size_val):,} sq ft")
            except (TypeError, ValueError):
                spec_pills.append(f"{size_val} sq ft")
        beds_val = prop.get("bedrooms", "")
        if str(beds_val).strip() and not (ptype == "plot" and str(beds_val).strip() == "0"):
            spec_pills.append(f"{beds_val} Bed")
        bath_val = prop.get("bathrooms", "")
        if str(bath_val).strip():
            spec_pills.append(f"{bath_val} Bath")
        pills_html = "".join(
            f'<span class="pt-spec-pill">{html_lib.escape(sp)}</span>'
            for sp in spec_pills
        )

        st.markdown(
            '<div class="pt-card-meta-block">'
            f'<div class="pt-card-price">{html_lib.escape(_format_card_price(prop))}</div>'
            f'<div class="pt-card-subline" title="{html_lib.escape(subline)}">{html_lib.escape(subline)}</div>'
            f'<div class="pt-card-specs">{pills_html}</div>'
            '</div>',
            unsafe_allow_html=True,
        )

        book_clicked = st.button(
            book_btn_label,
            key=f"book_card_{msg_idx}_{pid}",
            type="primary",
            disabled=is_group_locked,
            use_container_width=True,
        )

        if has_photos:
            if st.button(
                "View Photos",
                key=f"view_photos_{msg_idx}_{pid}",
                type="secondary",
                use_container_width=True,
            ):
                st.session_state["active_gallery_dialog"] = {
                    "property_id": pid,
                    "listing_id": lookup_id,
                    "area": area,
                    "type": ptype,
                    "listing": listing,
                    "listing_url": listing_url,
                }
                st.session_state["gallery_photo_idx"] = 0
                st.session_state["gallery_fullscreen"] = False
                st.session_state["_gallery_last_pid"] = pid
                st.rerun()
        else:
            st.markdown('<span class="pt-hidden-btn-marker"></span>', unsafe_allow_html=True)
            st.button(
                "View Photos",
                key=f"view_photos_placeholder_{msg_idx}_{pid}",
                type="secondary",
                disabled=True,
                use_container_width=True,
            )

        if book_clicked and not is_group_locked:
            covering = agent.agents_for_area(area) if area else []
            if not covering:
                st.session_state[warn_key] = (
                    f"No active agent currently covers {area or 'this area'}, "
                    f"so viewings cannot be booked for Property {pid} right now."
                )
                st.rerun()
            else:
                st.session_state.pop(warn_key, None)
                st.session_state["show_list_property_form"] = False
                if st.session_state.pending_action is not None or st.session_state.pending_checkpoint is not None:
                    st.session_state.pending_action = None
                    st.session_state.pending_submitting = None
                    st.session_state.pending_checkpoint = None
                    if st.session_state.chat_id:
                        try:
                            durable.save_web_checkpoint(st.session_state.chat_id, None)
                        except Exception:
                            pass
                    if st.session_state.gemini_contents:
                        last_turn = st.session_state.gemini_contents[-1]
                        has_fc = any(
                            getattr(p, "function_call", None) is not None
                            for p in (getattr(last_turn, "parts", None) or [])
                        )
                        if getattr(last_turn, "role", None) == "model" and has_fc:
                            st.session_state.gemini_contents.pop()
                st.session_state["active_card_selection"] = {
                    "search_msg_idx": msg_idx,
                    "property_id": pid,
                    "after_msg_count": len(st.session_state.messages),
                }
                book_prompt = f"I would like to book a viewing for Property {pid} in {area}."
                st.session_state.messages.append({"role": "user", "content": book_prompt})
                if not st.session_state.chat_id:
                    st.session_state.chat_id = new_chat_id()
                    st.session_state.chat_started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                persist_chat()
                st.session_state.queued_prompt = book_prompt
                st.rerun()

        if _is_valid_zameen_url(listing_url):
            st.markdown(
                f'<div class="pt-zameen-wrap">'
                f'<a class="pt-zameen-link" href="{html_lib.escape(listing_url, quote=True)}" '
                f'target="_blank" rel="noopener noreferrer">View on Zameen.com &#8599;</a>'
                f'</div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                '<div class="pt-zameen-wrap pt-zameen-placeholder" aria-hidden="true">'
                '<span class="pt-zameen-link">View on Zameen.com &#8599;</span>'
                '</div>',
                unsafe_allow_html=True,
            )

        if st.session_state.get(warn_key):
            st.warning(st.session_state[warn_key])


def _is_explicit_reshow_request(user_text: str) -> bool:
    """Return True if the user explicitly asked to view a property or its photos again."""
    u = " ".join(str(user_text or "").lower().split())
    if not u:
        return False
    if any(tok in u for tok in ("book", "viewing", "reschedul", "cancel", "appointment", "free slot")):
        return False
    if any(tok in u for tok in ("photo", "photos", "pic", "pics", "picture", "pictures", "image", "images", "gallery", "tasveer", "tasweer")):
        return True
    has_show_verb = any(tok in u for tok in ("show", "dikha", "dikhao", "dikhaye", "again", "wapas", "dobara", "card"))
    has_prop_ref = bool(re.search(r"\b(property|flat|house|portion|plot|#?\d{2,4}|it|that|ye|yeh|woh)\b", u))
    return has_show_verb and has_prop_ref


def _message_should_show_cards(messages: List[Dict[str, Any]], idx: int) -> bool:
    """
    Decide whether assistant message `idx` should render buyer property cards.
    Shows cards only where search results are first listed (or when explicitly re-requested),
    never repeating property cards on booking/slot/confirm/success follow-up turns.
    """
    if not messages or idx < 0 or idx >= len(messages):
        return False
    suppressed_tools = {"book_viewing", "cancel_viewing", "reschedule_viewing", "find_free_slots"}
    shown_pids: set[str] = set()

    for i in range(idx + 1):
        m = messages[i]
        should_show = False
        if (
            m.get("role") == "assistant"
            and not m.get("error")
            and not m.get("is_staged")
            and not m.get("booking_success")
        ):
            tools = m.get("tools") or []
            has_suppressed = any(str(t.get("name", "")) in suppressed_tools for t in tools)
            if not has_suppressed:
                cards = _collect_buyer_cards(m)
                if cards:
                    search_tools = [
                        t for t in tools
                        if str(t.get("name", "")) == "search_properties"
                        and isinstance(t.get("result"), dict)
                        and t["result"].get("status") == "success"
                    ]
                    is_general = any(
                        not str((t.get("args") or {}).get("property_id") or "").strip()
                        for t in search_tools
                    )
                    has_unseen = any(
                        str(p.get("property_id", "")).strip() not in shown_pids
                        for p in cards
                    )
                    prev_user = ""
                    for j in range(i - 1, -1, -1):
                        if messages[j].get("role") == "user":
                            prev_user = str(messages[j].get("content", ""))
                            break
                    explicit_reshow = _is_explicit_reshow_request(prev_user)
                    should_show = is_general or has_unseen or explicit_reshow
                    if should_show:
                        for p in cards:
                            pid = str(p.get("property_id", "")).strip()
                            if pid:
                                shown_pids.add(pid)
        if i == idx:
            return should_show
    return False


def _is_change_of_mind_message(user_text: str) -> bool:
    """Return True if user expresses changing mind, skipping, or wanting a different property before confirm."""
    u = " ".join(str(user_text or "").lower().split())
    if not u:
        return False
    phrases = (
        "changed my mind",
        "change my mind",
        "never mind",
        "nevermind",
        "don't book",
        "do not book",
        "dont book",
        "cancel booking",
        "skip booking",
        "not interested",
        "another property",
        "different property",
        "other property",
        "something else",
        "irada badal",
        "nahi book",
        "book mat",
        "book nahi",
        "mat book",
        "rehne do",
        "rehne dein",
        "chhor do",
        "chhor dein",
        "koi aur property",
        "doosri property",
        "dusri property",
        "aur dikhao",
    )
    return any(p in u for p in phrases)


def _derive_card_booking_state(
    messages: List[Dict[str, Any]],
    pending_action: Optional[Dict[str, Any]] = None,
    card_selection: Optional[Dict[str, Any]] = None,
    viewings_by_bid: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Compute which search result message (if any) currently has its 'Book a Viewing' buttons locked
    and which property_id should display 'Selected'.

    Unlocks cleanly on Confirm Cancel, booking failure, turn API/quota error, customer change-of-mind
    or pending-confirm interruption, same-property cancel_viewing, or a newer property search.
    """
    bid_to_pid: Dict[str, str] = {
        str(k).strip().upper(): str(v).strip()
        for k, v in (viewings_by_bid or {}).items()
        if str(k).strip() and str(v).strip()
    }
    search_card_pids: Dict[int, set[str]] = {}
    last_shown_idx: Optional[int] = None

    locked_idx: Optional[int] = None
    selected_pid: Optional[str] = None
    is_confirmed = False
    sel_after_count = 0

    if isinstance(card_selection, dict) and str(card_selection.get("property_id", "")).strip():
        raw_idx = card_selection.get("search_msg_idx")
        if raw_idx is not None:
            locked_idx = int(raw_idx)
        selected_pid = str(card_selection.get("property_id", "")).strip()
        sel_after_count = int(card_selection.get("after_msg_count", 0) or 0)

    def _find_search_idx_for_pid(pid: str, before_idx: int) -> Optional[int]:
        for s_idx in sorted(search_card_pids.keys(), reverse=True):
            if s_idx <= before_idx and pid in search_card_pids[s_idx]:
                return s_idx
        return last_shown_idx

    def _extract_pid(text: Any) -> str:
        m = re.search(r"\bProperty(?:\s+ID)?\s+#?(\w+)\b", str(text or ""), re.IGNORECASE)
        return m.group(1).strip() if m else ""

    def _extract_bid(text: Any) -> str:
        m = re.search(r"\b(PT-[A-Z0-9]{4,10})\b", str(text or ""), re.IGNORECASE)
        return m.group(1).strip().upper() if m else ""

    for i, m in enumerate(messages or []):
        if _message_should_show_cards(messages, i):
            pids_here = {
                str(p.get("property_id", "")).strip()
                for p in _collect_buyer_cards(m)
                if str(p.get("property_id", "")).strip()
            }
            search_card_pids[i] = pids_here
            last_shown_idx = i
            if locked_idx is not None and i > locked_idx:
                locked_idx = None
                selected_pid = None
                is_confirmed = False

        role = m.get("role")
        if role == "user":
            if selected_pid is not None and not is_confirmed and i >= sel_after_count:
                prev_staged = i > 0 and bool(messages[i - 1].get("is_staged"))
                if _is_change_of_mind_message(str(m.get("content", ""))) or prev_staged:
                    locked_idx = None
                    selected_pid = None
                    is_confirmed = False
            continue

        if role != "assistant":
            continue

        if m.get("error"):
            if selected_pid is not None and not is_confirmed and i >= sel_after_count:
                locked_idx = None
                selected_pid = None
                is_confirmed = False
            continue

        for t in (m.get("tools") or []):
            t_name = str(t.get("name", ""))
            t_args = t.get("args") or {}
            t_res = t.get("result") or {}
            t_status = str(t_res.get("status", "")).strip().lower() if isinstance(t_res, dict) else ""

            if t_name == "book_viewing":
                b_pid = str(t_args.get("property_id") or "").strip()
                if not b_pid and isinstance(t_res, dict):
                    b_pid = _extract_pid(t_res.get("message")) or _extract_pid(t.get("summary"))
                b_bid = ""
                if isinstance(t_res, dict):
                    b_bid = str(t_res.get("booking_id") or "").strip().upper() or _extract_bid(t_res.get("message"))
                if not b_bid:
                    b_bid = _extract_bid(t.get("summary"))
                if b_bid and b_pid:
                    bid_to_pid[b_bid] = b_pid

                if t_status == "success" and b_pid:
                    selected_pid = b_pid
                    is_confirmed = True
                    if locked_idx is None:
                        locked_idx = _find_search_idx_for_pid(b_pid, i)
                elif t_status in ("cancelled", "error") and i >= sel_after_count and not is_confirmed:
                    locked_idx = None
                    selected_pid = None
                    is_confirmed = False

            elif t_name == "cancel_viewing" and t_status == "success":
                c_pid = str(t_res.get("property_id") or "").strip() if isinstance(t_res, dict) else ""
                if not c_pid and isinstance(t_res, dict):
                    c_pid = _extract_pid(t_res.get("message"))
                if not c_pid:
                    c_pid = _extract_pid(t.get("summary"))
                c_bid = str(t_args.get("booking_id") or "").strip().upper()
                if not c_bid and isinstance(t_res, dict):
                    c_bid = str(t_res.get("booking_id") or "").strip().upper() or _extract_bid(t_res.get("message"))
                if not c_bid:
                    c_bid = _extract_bid(t.get("summary"))
                if not c_pid and c_bid:
                    c_pid = bid_to_pid.get(c_bid, "")

                if selected_pid is not None and c_pid and c_pid == selected_pid and i >= sel_after_count:
                    locked_idx = None
                    selected_pid = None
                    is_confirmed = False

    if isinstance(pending_action, dict) and pending_action.get("name") == "book_viewing":
        pa_pid = str((pending_action.get("args") or {}).get("property_id") or "").strip()
        if pa_pid:
            selected_pid = pa_pid
            is_confirmed = False
            if locked_idx is None:
                locked_idx = _find_search_idx_for_pid(pa_pid, len(messages or []))

    return {
        "locked_search_idx": locked_idx,
        "selected_pid": selected_pid,
        "is_confirmed": is_confirmed,
    }


def _render_buyer_cards_for_message(
    msg: Dict[str, Any],
    msg_idx: int,
    lock_state: Optional[Dict[str, Any]] = None,
) -> None:
    cards = _collect_buyer_cards(msg)
    if not cards:
        return
    per_page = 3
    total_pages = (len(cards) + per_page - 1) // per_page
    page_key = f"cards_page_{msg_idx}"
    page = int(st.session_state.get(page_key, 0) or 0)
    page = max(0, min(page, total_pages - 1))
    st.session_state[page_key] = page
    page_cards = cards[page * per_page: (page + 1) * per_page]

    if total_pages > 1:
        col_prev, col_mid, col_next = st.columns([0.55, 8.9, 0.55], vertical_alignment="center")
        with col_prev:
            if st.button(
                "‹",
                key=f"cards_prev_{msg_idx}",
                disabled=(page <= 0),
                help="Previous properties",
                use_container_width=True,
            ):
                st.session_state[page_key] = max(0, page - 1)
                st.rerun()
        with col_mid:
            grid_cols = st.columns(per_page, gap="medium")
            for col_slot, prop in zip(grid_cols, page_cards):
                with col_slot:
                    _render_single_buyer_card(prop, msg_idx, lock_state=lock_state)
        with col_next:
            if st.button(
                "›",
                key=f"cards_next_{msg_idx}",
                disabled=(page >= total_pages - 1),
                help="Next properties",
                use_container_width=True,
            ):
                st.session_state[page_key] = min(total_pages - 1, page + 1)
                st.rerun()

        dots_html = "".join(
            f'<span class="pt-dot{" pt-dot-active" if i == page else ""}"></span>'
            for i in range(total_pages)
        )
        st.markdown(f'<div class="pt-carousel-dots">{dots_html}</div>', unsafe_allow_html=True)
    else:
        grid_cols = st.columns(per_page, gap="medium")
        for col_slot, prop in zip(grid_cols, page_cards):
            with col_slot:
                _render_single_buyer_card(prop, msg_idx, lock_state=lock_state)


def _clear_gallery_dialog() -> None:
    """Clear gallery dialog state on Close button, X click, or Esc dismiss."""
    st.session_state.pop("active_gallery_dialog", None)
    st.session_state["gallery_photo_idx"] = 0
    st.session_state["gallery_fullscreen"] = False
    st.session_state.pop("_gallery_last_pid", None)


def _step_gallery_idx(delta: int, total: int) -> None:
    cur = int(st.session_state.get("gallery_photo_idx", 0) or 0)
    st.session_state["gallery_photo_idx"] = max(0, min(total - 1, cur + delta))


def _set_gallery_idx(idx: int) -> None:
    st.session_state["gallery_photo_idx"] = max(0, int(idx))


def _toggle_gallery_fullscreen() -> None:
    st.session_state["gallery_fullscreen"] = not bool(st.session_state.get("gallery_fullscreen"))


@st.dialog("Property Photos", width="large", dismissible=True, on_dismiss=_clear_gallery_dialog)
def _render_photo_gallery_dialog() -> None:
    """Lazy-loaded large photo gallery modal with prev/next arrows, thumbnails, Zameen link & fullscreen."""
    info = st.session_state.get("active_gallery_dialog") or {}
    pid = str(info.get("property_id", "")).strip()
    lookup_id = str(info.get("listing_id", "")).strip() or pid
    area = str(info.get("area", "")).strip()
    ptype = str(info.get("type", "")).strip().title()
    listing = str(info.get("listing", "")).strip().upper()
    listing_url = str(info.get("listing_url", "")).strip()

    if st.session_state.get("_gallery_last_pid") != pid:
        st.session_state["gallery_photo_idx"] = 0
        st.session_state["gallery_fullscreen"] = False
        st.session_state["_gallery_last_pid"] = pid

    gallery_paths = [gp for gp in listings.get_listing_gallery_photos(lookup_id) if Path(gp).is_file()]
    if not gallery_paths:
        thumb_fallback = listings.get_listing_card_thumb(lookup_id)
        if thumb_fallback and Path(thumb_fallback).is_file():
            gallery_paths = [thumb_fallback]

    is_full = bool(st.session_state.get("gallery_fullscreen"))
    if is_full:
        st.markdown(
            '<style>'
            '[data-testid="stDialog"] [role="dialog"] {'
            'width: 96vw !important; max-width: 96vw !important; min-height: 92vh !important;'
            '}'
            '</style>',
            unsafe_allow_html=True,
        )

    title_bits = [f"Property #{pid}"]
    if area:
        title_bits.append(area)
    if ptype or listing:
        title_bits.append(" · ".join(x for x in (ptype, listing) if x))
    st.markdown(
        f'<div class="pt-dialog-header">{html_lib.escape(" · ".join(title_bits))}</div>',
        unsafe_allow_html=True,
    )

    if not gallery_paths:
        st.info("Photos coming soon.")
        if st.button("Close", key="gal_close_empty", type="secondary"):
            _clear_gallery_dialog()
            st.rerun()
        return

    total = len(gallery_paths)
    cur_idx = int(st.session_state.get("gallery_photo_idx", 0) or 0)
    cur_idx = max(0, min(cur_idx, total - 1))
    st.session_state["gallery_photo_idx"] = cur_idx

    main_uri = _read_image_data_uri(gallery_paths[cur_idx])
    c_prev, c_main, c_next = st.columns([0.7, 8.6, 0.7], vertical_alignment="center")
    with c_prev:
        st.button(
            "‹",
            key="gal_prev_btn",
            disabled=(cur_idx <= 0),
            on_click=_step_gallery_idx,
            args=(-1, total),
            use_container_width=True,
            help="Previous photo",
        )
    with c_main:
        if main_uri:
            img_cls = "pt-dialog-main-img-full" if is_full else "pt-dialog-main-img"
            st.markdown(
                f'<img class="{img_cls}" src="{main_uri}" alt="Photo {cur_idx + 1} of {total}">',
                unsafe_allow_html=True,
            )
            st.button(
                "Exit Full Screen" if is_full else "⛶",
                key="gal_fs_toggle",
                on_click=_toggle_gallery_fullscreen,
                help="Exit full screen" if is_full else "View full screen",
            )
        else:
            st.info("Photo could not be loaded.")
    with c_next:
        st.button(
            "›",
            key="gal_next_btn",
            disabled=(cur_idx >= total - 1),
            on_click=_step_gallery_idx,
            args=(1, total),
            use_container_width=True,
            help="Next photo",
        )

    st.markdown(f'<div class="pt-dialog-counter">{cur_idx + 1} / {total}</div>', unsafe_allow_html=True)

    if not is_full and total > 1:
        thumb_cols = st.columns(total, gap="small")
        for i, (t_col, t_path) in enumerate(zip(thumb_cols, gallery_paths)):
            t_uri = _read_image_data_uri(t_path)
            with t_col:
                frame_cls = "pt-thumb-frame pt-thumb-frame-active" if i == cur_idx else "pt-thumb-frame"
                if t_uri:
                    st.markdown(
                        f'<div class="{frame_cls}"><img class="pt-thumb-img" src="{t_uri}" alt="Thumb {i + 1}"></div>',
                        unsafe_allow_html=True,
                    )
                st.button(
                    f"{i + 1}",
                    key=f"gal_thumb_{pid}_{i}",
                    type="primary" if i == cur_idx else "secondary",
                    on_click=_set_gallery_idx,
                    args=(i,),
                    use_container_width=True,
                )

    foot_left, foot_right = st.columns([2, 1], gap="small")
    with foot_left:
        if _is_valid_zameen_url(listing_url):
            st.link_button("View on Zameen.com ↗", listing_url, use_container_width=True)
    with foot_right:
        if st.button("Close", key="gal_close_btn", type="secondary", use_container_width=True):
            _clear_gallery_dialog()
            st.rerun()


def _recent_user_uses_roman_urdu(messages: List[Dict[str, Any]]) -> bool:
    """Detect if recent customer prompts are in Roman Urdu rather than English."""
    recent_user = " ".join(
        str(m.get("content", "")).lower()
        for m in reversed(messages or [])
        if m.get("role") == "user"
    )[:500]
    urdu_markers = (
        "mein ", " hai", " hain", "apna", "apni", "apne", "bechn", "lagwan",
        "lagan", "kiray", "chahiye", "humara", "mera ", "meri ", "karna", "karni", "abhi ",
    )
    return any(tok in recent_user for tok in urdu_markers)


def render_list_property_form() -> None:
    """Render the owner property submission form (matching Prime Time theme, preserves errors)."""
    if st.session_state.get("listing_submit_success"):
        st.success(st.session_state.pop("listing_submit_success"))

    if not st.session_state.get("show_list_property_form"):
        return

    area_options = [
        "Clifton",
        "DHA Phase 6",
        "DHA Phase 7",
        "Gulshan-e-Iqbal",
        "Gulistan-e-Jauhar",
        "North Nazimabad",
        "Bahadurabad",
        "Other",
    ]
    is_submitting = bool(st.session_state.get("listing_submitting"))

    with st.container(border=True):
        st.markdown(
            '<div class="pt-listing-form-marker"></div>'
            '<div class="pt-listing-form-title">List Your Property</div>'
            '<div class="pt-listing-form-sub">'
            'Submit your property for Owner review. Your name and phone stay strictly private.'
            '</div>',
            unsafe_allow_html=True,
        )

        if st.session_state.get("listing_form_error"):
            st.error(st.session_state.pop("listing_form_error"))

        r1c1, r1c2, r1c3 = st.columns(3)
        with r1c1:
            listing_val = st.selectbox("Listing For", ["rent", "sale"], key="lf_listing")
        with r1c2:
            type_val = st.selectbox("Property Type", ["flat", "house", "portion", "plot"], key="lf_type")
        with r1c3:
            area_choice = st.selectbox("Area", area_options, key="lf_area_choice")

        custom_area = ""
        if area_choice == "Other":
            custom_area = st.text_input("Specify Karachi Area", key="lf_area_custom", placeholder="e.g. PECHS")
        area_val = custom_area.strip() if area_choice == "Other" else area_choice

        r2c1, r2c2 = st.columns(2)
        with r2c1:
            price_val = st.number_input("Price (PKR)", min_value=1000, step=5000, value=150000, key="lf_price")
        with r2c2:
            size_val = st.number_input("Size (sq ft)", min_value=100, step=50, value=1200, key="lf_size")

        r3c1, r3c2 = st.columns(2)
        with r3c1:
            bed_val = st.number_input("Bedrooms", min_value=0, max_value=20, value=0 if type_val == "plot" else 2, key="lf_bedrooms")
        with r3c2:
            bath_val = st.number_input("Bathrooms", min_value=0, max_value=20, value=0 if type_val == "plot" else 2, key="lf_bathrooms")
            if type_val == "plot":
                st.caption("0 bathrooms allowed for plots.")

        r4c1, r4c2 = st.columns(2)
        with r4c1:
            owner_name = st.text_input("Owner Name", key="lf_owner_name", placeholder="Full name")
        with r4c2:
            owner_phone = st.text_input("Owner Phone", key="lf_owner_phone", placeholder="e.g. 0300-1234567")

        photos = st.file_uploader(
            "Property Photos (1–6, JPG/PNG, max 5 MB each)",
            type=["jpg", "jpeg", "png"],
            accept_multiple_files=True,
            key="lf_photos",
        )

        btn_sub, btn_can, _ = st.columns([1.8, 1.2, 3])
        with btn_sub:
            submit_clicked = st.button(
                "Submitting..." if is_submitting else "Submit for Review",
                key="lf_submit_btn",
                type="primary",
                use_container_width=True,
                disabled=is_submitting,
            )
        with btn_can:
            if st.button("Cancel", key="lf_cancel_btn", type="secondary", use_container_width=True, disabled=is_submitting):
                st.session_state["show_list_property_form"] = False
                st.session_state["listing_submitting"] = False
                st.rerun()

        if submit_clicked:
            st.session_state["listing_submitting"] = True
            token = str(st.session_state.get("listing_submit_token") or uuid.uuid4().hex)
            res = listings.submit_listing(
                listing=listing_val,
                prop_type=type_val,
                area=area_val,
                price_pkr=price_val,
                size_sqft=size_val,
                bedrooms=bed_val,
                bathrooms=bath_val,
                owner_name=owner_name,
                owner_phone=owner_phone,
                photos=photos or [],
                submit_token=token,
            )
            st.session_state["listing_submitting"] = False
            if res.get("status") != "success":
                if res.get("code") == "no_active_agent":
                    st.session_state["listing_form_error"] = (
                        "Abhi is area mein humara koi agent nahi hai."
                        if _recent_user_uses_roman_urdu(st.session_state.messages)
                        else "We don't have an active agent covering this area right now."
                    )
                else:
                    st.session_state["listing_form_error"] = res.get("message", "Could not submit listing.")
                st.rerun()
            else:
                for k in (
                    "lf_listing",
                    "lf_type",
                    "lf_area_choice",
                    "lf_area_custom",
                    "lf_price",
                    "lf_size",
                    "lf_bedrooms",
                    "lf_bathrooms",
                    "lf_owner_name",
                    "lf_owner_phone",
                    "lf_photos",
                ):
                    st.session_state.pop(k, None)
                st.session_state["listing_submit_token"] = uuid.uuid4().hex
                st.session_state["show_list_property_form"] = False
                st.session_state["listing_submit_success"] = (
                    f"Submitted listing {res.get('listing_id', '')} for review. "
                    "Once approved by the Owner, it will appear to buyers."
                )
                st.rerun()


_has_cancel_tool = any(
    str(t.get("name", "")) == "cancel_viewing"
    for m in st.session_state.messages
    for t in (m.get("tools") or [])
)
_viewings_bid_map: Dict[str, str] = {}
if _has_cancel_tool:
    try:
        for _vr in agent.load_viewings():
            _bid = str(_vr.get("booking_id", "")).strip().upper()
            _pid = str(_vr.get("property_id", "")).strip()
            if _bid and _pid:
                _viewings_bid_map[_bid] = _pid
    except Exception:
        pass

_card_lock_state = _derive_card_booking_state(
    st.session_state.messages,
    pending_action=st.session_state.get("pending_action"),
    card_selection=st.session_state.get("active_card_selection"),
    viewings_by_bid=_viewings_bid_map,
)
if _card_lock_state.get("locked_search_idx") is None and st.session_state.get("active_card_selection") is not None:
    st.session_state.active_card_selection = None
    if st.session_state.chat_id:
        try:
            durable.clear_state("card_selections", st.session_state.chat_id)
        except Exception:
            pass

for idx, msg in enumerate(st.session_state.messages):
    role = msg.get("role", "assistant")
    avatar = PT_AVATAR_URI if role == "assistant" else None

    with st.chat_message(role, avatar=avatar):
        # Message body
        if msg.get("error"):
            st.markdown(
                f'<div style="background-color: #FEF2F2; border: 1px solid #FEE2E2; border-radius: 8px; '
                f'padding: 12px 16px; color: #991B1B; font-size: 0.9rem;">'
                f'<strong>Notice:</strong> {html_lib.escape(str(msg["content"]))}</div>',
                unsafe_allow_html=True,
            )
            if (
                idx == len(st.session_state.messages) - 1
                and role == "assistant"
                and msg.get("retry")
            ):
                if st.button("Try again", key=f"retry_{idx}"):
                    st.session_state.messages.pop()
                    run_agent_turn(user_prompt=None)
                    persist_chat()
                    st.rerun()
        else:
            formatted_content = format_links_markdown(msg.get("content", ""))
            st.markdown(formatted_content)

        # Summary cards for Booking Confirmed / Viewing Rescheduled / Viewing Cancelled
        render_action_card(msg)

    if role == "assistant" and not msg.get("error"):
        if _message_should_show_cards(st.session_state.messages, idx):
            _render_buyer_cards_for_message(msg, idx, lock_state=_card_lock_state)
        if msg.get("show_list_property_btn"):
            if st.button("List My Property", key=f"list_prop_btn_{idx}", type="primary"):
                st.session_state["show_list_property_form"] = True
                if not st.session_state.get("listing_submit_token"):
                    st.session_state["listing_submit_token"] = uuid.uuid4().hex
                st.rerun()

    # "What I checked": friendly line per tool, real tool call underneath (shown BELOW the reply)
    tools = msg.get("tools", [])
    if tools:
        with st.expander(f"What I checked ({len(tools)})", expanded=False):
            for t in tools:
                line, state = describe_tool_for_display(t)
                mark, color = {"ok": ("✓", "#2E7D5B"), "fail": ("✕", "#B4443A")}.get(state, ("•", "#8C7B65"))
                t_args = t.get("args", {}) or {}
                args_fmt = html_lib.escape(", ".join(
                    f"{k}='{v}'" if isinstance(v, str) else f"{k}={v}"
                    for k, v in t_args.items()
                ))
                st.markdown(
                    '<div class="tool-call-box">'
                    '<div style="font-family:Inter,sans-serif;font-size:0.86rem;font-weight:600;color:#0F2A4A;">'
                    f'<span style="color:{color};margin-right:6px;">{mark}</span>{html_lib.escape(line)}</div>'
                    f'<div class="tool-call-res">{html_lib.escape(str(t.get("name")))}({args_fmt})</div>'
                    '</div>',
                    unsafe_allow_html=True,
                )


render_list_property_form()
if st.session_state.get("active_gallery_dialog"):
    _render_photo_gallery_dialog()


# ==============================================================================
# Customer Confirmation Card (Book / Cancel / Reschedule — sample layout)
# ==============================================================================

if st.session_state.pending_action is not None:
    act = st.session_state.pending_action
    t_name = act["name"]
    t_args = act["args"]

    if t_name == "book_viewing":
        card_title = "Confirm your booking"
        confirm_btn_label = "Confirm booking"
        variant_cls = ""
        vt = format_viewing_readable(t_args.get("viewing_time", ""))
        parts = vt.split(" - ", 1)
        p_rows = [
            ("Property", f"Property {t_args.get('property_id', '')}"),
            ("Date", parts[0] if parts else vt),
        ]
        if len(parts) > 1:
            p_rows.append(("Time", parts[1]))
        p_rows.append(("Customer", t_args.get("customer_name", "")))
        footer_row = ("Action", "New viewing booking")
    elif t_name == "reschedule_viewing":
        card_title = "Confirm your reschedule"
        confirm_btn_label = "Confirm reschedule"
        variant_cls = " pending-card-resched"
        nt = format_viewing_readable(t_args.get("new_time", ""))
        parts = nt.split(" - ", 1)
        p_rows = [
            ("Booking ID", t_args.get("booking_id", "")),
            ("Customer", t_args.get("customer_name", "")),
            ("New Date", parts[0] if parts else nt),
        ]
        if len(parts) > 1:
            p_rows.append(("New Time", parts[1]))
        if t_args.get("different_agent"):
            p_rows.append(("Agent change", "Requested"))
        footer_row = ("Action", "Update viewing time")
    else:
        card_title = "Confirm your cancellation"
        confirm_btn_label = "Confirm cancellation"
        variant_cls = " pending-card-cancel"
        p_rows = [
            ("Booking ID", t_args.get("booking_id", "")),
            ("Customer", t_args.get("customer_name", "")),
        ]
        footer_row = ("Action", "Cancel booked viewing")

    submitting_mode = st.session_state.get("pending_submitting")
    is_submitting = submitting_mode in ("confirm", "cancel")
    wait_msg = ""
    if submitting_mode == "confirm":
        wait_msg = {
            "book_viewing": "Please wait, booking your viewing...",
            "cancel_viewing": "Please wait, cancelling your booking...",
            "reschedule_viewing": "Please wait, rescheduling your viewing...",
        }.get(t_name, "Please wait, processing your request...")
    elif submitting_mode == "cancel":
        wait_msg = "Please wait, cancelling your request..."

    pill_text = "PROCESSING" if is_submitting else "PENDING"
    pill_cls = "pending-pill pending-pill-processing" if is_submitting else "pending-pill"
    status_html = (
        f'<div class="pending-status">{html_lib.escape(wait_msg)}</div>'
        if wait_msg
        else ""
    )

    p_rows_html = "".join(
        f'<div class="pending-row"><span class="pending-label">{html_lib.escape(str(lbl))}</span>'
        f'<span class="pending-val">{html_lib.escape(str(val))}</span></div>'
        for lbl, val in p_rows if val
    )
    st.markdown(
        f'<div class="pending-card{variant_cls}">'
        '<div class="pending-top">'
        f'<div class="pending-title">{card_title}</div>'
        f'<span class="{pill_cls}">{pill_text}</span>'
        '</div>'
        f'{p_rows_html}'
        '<div class="pending-divider"></div>'
        f'<div class="pending-row"><span class="pending-label">{html_lib.escape(footer_row[0])}</span>'
        f'<span class="pending-val">{html_lib.escape(footer_row[1])}</span></div>'
        f'{status_html}'
        '</div>',
        unsafe_allow_html=True,
    )

    btn_col1, btn_col2, _ = st.columns([1.6, 1.4, 3])
    with btn_col1:
        if st.button(
            confirm_btn_label,
            type="primary",
            use_container_width=True,
            disabled=is_submitting,
            key=f"confirm_btn_{t_name}",
        ):
            st.session_state.pending_submitting = "confirm"
            st.rerun()

    with btn_col2:
        if st.button(
            "Cancel",
            type="secondary",
            use_container_width=True,
            disabled=is_submitting,
            key=f"cancel_btn_{t_name}",
        ):
            st.session_state.pending_submitting = "cancel"
            st.rerun()

    if submitting_mode in ("confirm", "cancel"):
        st.session_state.pending_submitting = None
        exec_result = _execute_ui_action_once(
            act,
            submitting_mode,
            st.session_state.guard_user_id,
            guards.check_identity,
            guards.log_event,
            tool_map.get,
            chat_id=str(st.session_state.chat_id or ""),
        )

        _cp_done = _serialize_pending_checkpoint("tool_done", act, tool_result=exec_result)
        st.session_state.pending_checkpoint = _cp_done
        try:
            durable.save_web_checkpoint(st.session_state.chat_id, _cp_done)
        except Exception:
            pass
        st.session_state.pending_action = None
        run_agent_turn(
            user_prompt=None,
            override_tool_result={
                "name": t_name,
                "args": t_args,
                "result": exec_result,
                "other_parts": act.get("other_parts", []),
                "prior_recorded": act.get("prior_recorded", []),
            },
        )
        persist_chat()
        st.rerun()


# ==============================================================================
# UI Piece 7: Sending a message
# - Empty chat: the centered search bar above (landing_prompt).
# - Chat started: the normal chat input at the bottom (like ChatGPT).
# ==============================================================================

bottom_input: Optional[str] = None
if chat_started:
    bottom_input = st.chat_input("Ask about a property or book a viewing...")

active_prompt = landing_prompt or bottom_input
if active_prompt:
    if st.session_state.pending_action is not None or st.session_state.pending_checkpoint is not None:
        if (
            isinstance(st.session_state.pending_action, dict)
            and st.session_state.pending_action.get("name") == "book_viewing"
        ):
            st.session_state.active_card_selection = None
            if st.session_state.chat_id:
                try:
                    durable.clear_state("card_selections", st.session_state.chat_id)
                except Exception:
                    pass
        st.session_state.pending_action = None
        st.session_state.pending_submitting = None
        st.session_state.pending_checkpoint = None
        if st.session_state.chat_id:
            try:
                durable.save_web_checkpoint(st.session_state.chat_id, None)
            except Exception:
                pass
        if st.session_state.gemini_contents:
            last_turn = st.session_state.gemini_contents[-1]
            has_fc = any(
                getattr(p, "function_call", None) is not None
                for p in (getattr(last_turn, "parts", None) or [])
            )
            if getattr(last_turn, "role", None) == "model" and has_fc:
                st.session_state.gemini_contents.pop()
    # Step 1: user ka message foran save karo aur screen redraw karo (message turant dikhe)
    st.session_state.messages.append({"role": "user", "content": active_prompt})
    if not st.session_state.chat_id:
        st.session_state.chat_id = new_chat_id()
        st.session_state.chat_started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    persist_chat()
    st.session_state.queued_prompt = active_prompt
    st.rerun()

queued = st.session_state.get("queued_prompt")
if queued:
    # Step 2: message screen par hai; ab assistant ki jagha "Checking availability..." dikhao,
    # phir jawab aane par redraw
    st.session_state.queued_prompt = None
    thinking = st.empty()
    thinking.markdown('<div class="thinking-text">Checking availability...</div>', unsafe_allow_html=True)
    _status_slot = thinking
    run_agent_turn(user_prompt=queued)
    thinking.empty()
    persist_chat()
    st.rerun()