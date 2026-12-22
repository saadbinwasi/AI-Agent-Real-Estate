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
import html as html_lib
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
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
from chat_log import new_chat_id, save_chat
import guards
from brain import (
    agent_tools,
    build_system_instruction,
    call_gemini_with_retry,
    clean_reply,
    format_tool_result,
    is_connection_error,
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
LOGO_PATH = Path(__file__).parent / "assets" / "logo.png"
LOGO_URI = "data:image/png;base64," + base64.b64encode(LOGO_PATH.read_bytes()).decode()
PT_AVATAR_URI = LOGO_URI  # chat avatar = company logo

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
    """Returns formatted free slots (sorted by agent, then by real clock time) for display."""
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

if "messages" not in st.session_state:
    st.session_state.messages = []

if "gemini_contents" not in st.session_state:
    st.session_state.gemini_contents = []

if "pending_action" not in st.session_state:
    st.session_state.pending_action = None

if "guard_user_id" not in st.session_state:
    st.session_state.guard_user_id = str(uuid.uuid4())

# Every chat gets its own id (CH-XXXXXX) so the admin console can show one person's chat on its own
if "chat_id" not in st.session_state:
    st.session_state.chat_id = None
    st.session_state.chat_started_at = ""


def persist_chat() -> None:
    """Save this chat to chat_logs/ so admin.py can show it. Safe: never raises."""
    if st.session_state.chat_id and st.session_state.messages:
        save_chat(st.session_state.chat_id, st.session_state.chat_started_at, st.session_state.messages)

# Rule 4 (staff approval) band hai: booking/cancel/reschedule seedha hota hai.
# Wapas on karne ke liye neeche False ko True kar do.
st.session_state.rule4_enabled = False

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
        system_instruction=build_system_instruction(),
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


def render_booking_confirmed(msg: Dict[str, Any]) -> None:
    """Booking kamyab hone par saaf 'Booking Confirmed' card dikhao (sirf display)."""
    try:
        booked = None
        for t in msg.get("tools", []):
            if t.get("name") == "book_viewing" and (t.get("result") or {}).get("status") == "success":
                booked = t
        if booked is None:
            raise ValueError("no successful booking found")
        args = booked.get("args", {}) or {}
        res = booked.get("result", {}) or {}
        prop = res.get("property_details") or {}

        rows = []
        if res.get("booking_id"):
            rows.append(("Booking ID", res.get("booking_id")))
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

        rows_html = "".join(
            f'<div class="confirm-row"><span class="confirm-label">{html_lib.escape(str(k))}</span>'
            f'<span class="confirm-value">{html_lib.escape(str(v))}</span></div>'
            for k, v in rows
        )
        agent_name = res.get("agent_name")
        foot = f"Our agent {agent_name} will contact you." if agent_name else "We look forward to seeing you."
        st.markdown(
            '<div class="confirm-card">'
            '<div class="confirm-head"><span class="confirm-check">&#10003;</span>'
            '<span class="confirm-title">Booking Confirmed</span></div>'
            f'{rows_html}'
            f'<div class="confirm-foot">{html_lib.escape(foot)}</div>'
            '</div>',
            unsafe_allow_html=True,
        )
    except Exception:
        st.success(f"Booked: {msg.get('booking_success')}")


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

            # If Rule 4 applies: execute non-mutating calls, then pause for human click
            if mutating_fc is not None:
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
        f'<div class="brand-block"><img class="brand-logo" src="{LOGO_URI}">'
        '<div><div class="brand-title">Prime Time Properties</div>'
        '<div class="brand-subtitle">Karachi Viewing Assistant</div></div></div>',
        unsafe_allow_html=True,
    )

    # New Chat Button (full width navy, ivory text, gold hover)
    if st.button("New Chat", use_container_width=True, type="primary"):
        st.session_state.messages = []
        st.session_state.gemini_contents = []
        st.session_state.pending_action = None
        st.session_state.landing_input = ""
        st.session_state.chat_id = None
        st.session_state.chat_started_at = ""
        st.rerun()

    # Staff approval before booking (Rule 4) stays always ON: rule4_enabled is initialised to True above.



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
            return f"{name.replace('_', ' ').capitalize()} → Declined by staff", "info"
    except Exception:
        pass
    return name.replace("_", " ").capitalize() + (f" → {status}" if status else ""), state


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

        # Booking confirmed card
        if msg.get("booking_success"):
            render_booking_confirmed(msg)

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


# ==============================================================================
# Staff Approval Prompt (Rule 4: gold top border card with Approve & Decline)
# ==============================================================================

if st.session_state.pending_action is not None:
    act = st.session_state.pending_action
    t_name = act["name"]
    t_args = act["args"]
    summary = act["summary"]

    # Make the **bold** markers in the summary show as real bold inside the HTML card
    summary_html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html_lib.escape(summary))

    with st.container(border=True):
        st.markdown(
            f'<div class="approval-marker"></div>'
            f'<div class="approval-card-title">Staff approval required</div>'
            f'<div class="approval-card-body">{summary_html}'
            f'<div class="approval-card-sub">Confirming will record this viewing in <code>viewings.csv</code> '
            f'and update <code>agent_slots.csv</code>.</div></div>',
            unsafe_allow_html=True,
        )

        btn_col1, btn_col2, _ = st.columns([1.5, 1.5, 3])
        with btn_col1:
            if st.button("Approve", type="primary", use_container_width=True):
                uid = st.session_state.guard_user_id
                ok_id, id_reply = guards.check_identity(uid, t_name, t_args)
                if not ok_id:
                    guards.log_event("streamlit", uid, "identity_check", "blocked", t_name)
                    result = {"status": "error", "message": id_reply}
                else:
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
                persist_chat()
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