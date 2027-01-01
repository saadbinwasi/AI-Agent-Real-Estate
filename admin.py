"""
admin.py - Agent Console for Prime Time Properties (a SEPARATE Streamlit app).

Run it on its own port so customers never see it:
    uv run streamlit run admin.py --server.port 8502

Each agent signs in with their own password and sees only their own dashboard:
weekly schedule, slots, upcoming bookings, notifications, and the properties
in THEIR areas only.

Passwords live in .env (one line per agent), for example:
    ADMIN_PASS_HAMZA=...
    ADMIN_PASS_SAAD=...
The variable name is ADMIN_PASS_ + the agent name from agents.csv in CAPITAL letters.

This file only READS the data (agents.csv, agent_slots.csv, properties.csv,
viewings_log.csv). The only things it writes are:
  - admin_seen.json (which notifications an agent has already read)
  - missing future rows in agent_slots.csv, using the same ensure_slots() that the
    customer app already calls (it never changes or deletes existing rows).
  - admin_chats_seen.json (which customer chats / how many messages each agent has already opened)

The "Conversations" tab shows the customer chats saved by app.py in chat_logs/
(one file per chat, so one person's conversation is never mixed with another's).
"""

import base64
import csv
import hashlib
import hmac
import html as html_lib
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import streamlit as st
from dotenv import load_dotenv

from agent import (
    BASE_DIR,
    activate_agent,
    add_agent,
    agents_for_area,
    deactivate_agent_safely,
    ensure_slots,
    is_agent_active,
    load_agents,
    load_properties,
    load_slots,
    make_property_name,
    update_agent,
)
from chat_log import chat_areas, load_chats
from followups import (
    approve_followup,
    get_chat_by_id,
    load_visible_followups,
    reject_followup,
)
from listings import (
    add_property_by_agent,
    approve_listing,
    find_orphaned_pending_listings,
    get_listing_gallery_photos,
    list_property_photo_entries,
    load_pending_listings,
    load_pending_listings_for_areas,
    reject_listing,
    update_property_by_agent,
)
from ai_usage import (
    EXCHANGE_RATE_ATTRIBUTION_URL,
    clear_manual_exchange_rate,
    format_chat_usage_badge,
    format_cost_display,
    format_tokens_display,
    load_pricing_config,
    now_karachi,
    resolve_usd_to_pkr,
    set_manual_exchange_rate,
    summarize_agent_usage,
    summarize_chat_usage,
    summarize_combined_usage,
    summarize_staff_assistant_usage,
    summarize_super_admin_usage,
)
import guards
import staff_assistant

load_dotenv(BASE_DIR / ".env")

VIEWINGS_LOG_CSV = BASE_DIR / "viewings_log.csv"
SEEN_FILE = BASE_DIR / "admin_seen.json"
CHAT_SEEN_FILE = BASE_DIR / "admin_chats_seen.json"
AGENT_AUTH_FILE = BASE_DIR / "agent_auth.json"
OWNER_ACCOUNT = "Owner (Super Admin)"
CHAT_REFRESH_SECONDS = 5   # the Conversations tab re-reads chat_logs/ this often
LOGO_PATH = BASE_DIR / "assets" / "logo.png"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_FAILS = 5        # wrong passwords allowed in a row ...
LOCK_SECONDS = 60    # ... then sign-in is locked for this many seconds

st.set_page_config(
    page_title="Agent Console | Prime Time Properties",
    page_icon="🏛️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

try:
    LOGO_URI = "data:image/png;base64," + base64.b64encode(LOGO_PATH.read_bytes()).decode()
except Exception:
    LOGO_URI = ""

esc = html_lib.escape

# Same palette and fonts as app.py: navy #0F2A4A, gold #B08D57, ivory #F7F4EE,
# border #E3E7ED, muted #6B7685, green #2E7D5B. Cormorant Garamond + Inter.
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;0,600;0,700;1,600&family=Inter:wght@400;500;600;700&display=swap');

    html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
        background-color: #FFFFFF !important;
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif !important;
        color: #1B2430;
    }
    [data-testid="stMainBlockContainer"], [data-testid="stMain"] .block-container {
        max-width: 1100px !important;
        padding: 2rem 1.5rem 4rem 1.5rem !important;
    }
    header[data-testid="stHeader"] { background: transparent !important; box-shadow: none !important; }
    /* No sidebar at all in the admin app, no Deploy, no menu, no footer */
    [data-testid="stDeployButton"], .stDeployButton, [data-testid="stAppDeployButton"],
    [data-testid="stMainMenu"], #MainMenu, footer, [data-testid="stDecoration"],
    [data-testid="stSidebar"], [data-testid="stExpandSidebarButton"],
    [data-testid="stSidebarCollapsedControl"], [data-testid="collapsedControl"] {
        display: none !important;
        visibility: hidden !important;
    }

    /* ---------- Buttons ---------- */
    button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primaryFormSubmit"] {
        background-color: #0F2A4A !important;
        border: 1px solid #0F2A4A !important;
        border-radius: 10px !important;
        font-weight: 600 !important;
        box-shadow: 0 2px 6px rgba(15, 42, 74, 0.10) !important;
        transition: all 0.2s ease !important;
    }
    button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primary"] *,
    button[data-testid="stBaseButton-primaryFormSubmit"], button[data-testid="stBaseButton-primaryFormSubmit"] * {
        color: #F7F4EE !important;
    }
    button[data-testid="stBaseButton-primary"]:hover, button[data-testid="stBaseButton-primaryFormSubmit"]:hover {
        background-color: #B08D57 !important;
        border-color: #B08D57 !important;
    }
    button[data-testid="stBaseButton-primary"]:disabled { opacity: 0.45 !important; }
    button[data-testid="stBaseButton-secondary"] {
        background-color: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 10px !important;
        font-weight: 500 !important;
        transition: all 0.2s ease !important;
    }
    button[data-testid="stBaseButton-secondary"], button[data-testid="stBaseButton-secondary"] * { color: #0F2A4A !important; }
    button[data-testid="stBaseButton-secondary"]:hover { border-color: #B08D57 !important; }

    /* ---------- Hero ---------- */
    .hero-card {
        background: linear-gradient(135deg, #0B1F36 0%, #12395F 100%);
        border: 1px solid #1E466F;
        border-radius: 14px;
        padding: 24px 30px;
        margin-bottom: 16px;
        box-shadow: 0 6px 24px rgba(15, 42, 74, 0.10);
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 18px;
    }
    .hero-main { display: flex; align-items: center; gap: 18px; min-width: 0; }
    .hero-logo-wrap {
        background: #FFFFFF; border-radius: 12px; padding: 6px;
        width: 58px; height: 58px; flex-shrink: 0;
        display: flex; align-items: center; justify-content: center;
    }
    .hero-logo-wrap img { width: 100%; height: 100%; object-fit: contain; }
    .hero-left { min-width: 0; }
    .hero-eyebrow { color: #C9A66B; font-size: 0.74rem; font-weight: 700; letter-spacing: 0.14em; text-transform: uppercase; margin-bottom: 4px; }
    .hero-card .hero-title {
        font-family: 'Cormorant Garamond', Georgia, serif !important;
        font-size: 2.2rem !important; font-weight: 600 !important;
        color: #F7F4EE !important; margin: 0 !important; line-height: 1.15 !important;
    }
    .hero-gold-line { height: 1.5px; width: 150px; background: linear-gradient(90deg, #B08D57 0%, rgba(176,141,87,0) 100%); margin: 9px 0 11px 0; }
    .hero-chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .lang-chip {
        background-color: rgba(255,255,255,0.08); color: #C3D0DF;
        border: 1px solid rgba(255,255,255,0.16); padding: 3px 10px;
        border-radius: 20px; font-size: 0.74rem; font-weight: 500; white-space: nowrap;
    }
    .hero-right { display: flex; align-items: center; gap: 14px; flex-shrink: 0; flex-wrap: wrap; justify-content: flex-end; }
    .ready-pill {
        display: inline-flex; align-items: center; gap: 6px;
        background-color: rgba(46,125,91,0.20); color: #A3E5C8;
        border: 1px solid rgba(46,125,91,0.50); padding: 4px 12px;
        border-radius: 20px; font-size: 0.78rem; font-weight: 600; white-space: nowrap;
    }
    .ready-dot { width: 7px; height: 7px; border-radius: 50%; background-color: #3FB984; box-shadow: 0 0 6px #3FB984; }
    .bell-wrap { position: relative; width: 44px; height: 44px; border-radius: 12px; background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.16); }
    .bell-icon {
        position: absolute; inset: 0;
        background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='%23F7F4EE' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'><path d='M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9'/><path d='M10.3 21a1.94 1.94 0 0 0 3.4 0'/></svg>") center / 22px 22px no-repeat;
    }
    .bell-badge {
        position: absolute; top: -7px; right: -7px; min-width: 20px; height: 20px; padding: 0 5px;
        border-radius: 10px; background: #B08D57; color: #FFFFFF; border: 2px solid #12395F;
        font-size: 0.68rem; font-weight: 700; display: flex; align-items: center; justify-content: center;
    }

    /* ---------- Stat cards ---------- */
    .stat-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin: 4px 0 18px 0; }
    .stat-card { background: #FFFFFF; border: 1px solid #E3E7ED; border-top: 3px solid #B08D57; border-radius: 12px; padding: 12px 16px; box-shadow: 0 4px 16px rgba(15,42,74,0.04); }
    .stat-label { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: #8C7B65; }
    .stat-value { font-family: 'Cormorant Garamond', Georgia, serif; font-size: 2rem; font-weight: 700; color: #0F2A4A; line-height: 1.15; margin-top: 2px; }
    .stat-sub { font-size: 0.76rem; color: #6B7685; }

    /* ---------- Tabs ---------- */
    [data-baseweb="tab-list"] { gap: 6px; }
    button[data-baseweb="tab"] { background: transparent !important; padding: 10px 14px !important; }
    button[data-baseweb="tab"] p { color: #6B7685 !important; font-weight: 600 !important; font-size: 0.9rem !important; }
    button[data-baseweb="tab"][aria-selected="true"] p { color: #0F2A4A !important; }
    [data-baseweb="tab-highlight"] { background-color: #B08D57 !important; height: 3px !important; }
    [data-baseweb="tab-border"] { background-color: #E3E7ED !important; }

    /* ---------- Cards, chips, rows ---------- */
    .booking-card { border: 1px solid #E3E7ED; border-radius: 12px; padding: 12px 16px; margin-bottom: 10px; background: #FFFFFF; box-shadow: 0 4px 16px rgba(15,42,74,0.04); }
    .booking-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; }
    .booking-name { font-weight: 600; color: #0F2A4A; font-size: 0.98rem; }
    .booking-prop { color: #8C7B65; font-size: 0.8rem; font-weight: 600; white-space: nowrap; }
    .booking-time { color: #1B2430; font-size: 0.88rem; margin-top: 4px; font-weight: 500; }
    .booking-meta { color: #6B7685; font-size: 0.8rem; margin-top: 2px; }
    .when-tag { display: inline-block; background: #F7F1E6; color: #8A6A3B; border: 1px solid #E8DCC3; border-radius: 10px; padding: 0 8px; font-size: 0.7rem; font-weight: 700; margin-left: 8px; }
    .slot-chip { display: inline-block; background-color: #EBF5F0; color: #2E7D5B; border: 1px solid #CDE7DB; padding: 3px 10px; border-radius: 12px; font-size: 0.76rem; font-weight: 600; margin: 2px 4px 2px 0; }
    .slot-chip-booked { background-color: #F7F1E6; color: #8A6A3B; border-color: #E8DCC3; }
    .slot-chip-off { background-color: #F1F4F8; color: #6B7685; border-color: #E3E7ED; }
    .day-row { display: flex; gap: 16px; align-items: flex-start; padding: 10px 14px; border: 1px solid #E3E7ED; border-radius: 12px; margin-bottom: 8px; background: #FFFFFF; }
    .day-row.today { background: #F7F4EE; border-left: 4px solid #B08D57; }
    .day-label { width: 92px; flex-shrink: 0; }
    .day-label b { color: #0F2A4A; font-size: 0.92rem; }
    .day-label span { display: block; color: #6B7685; font-size: 0.74rem; }
    .day-slots { flex: 1; min-width: 0; }
    .week-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 10px; }
    .week-card { border: 1px solid #E3E7ED; border-radius: 12px; padding: 12px; background: #FFFFFF; text-align: center; }
    .week-card.today { border-color: #B08D57; background: #F7F4EE; box-shadow: 0 4px 16px rgba(176,141,87,0.16); }
    .week-card.off { background: #F8FAFC; }
    .week-day { font-family: 'Cormorant Garamond', Georgia, serif; font-size: 1.3rem; font-weight: 700; color: #0F2A4A; }
    .week-hours { font-size: 0.8rem; color: #1B2430; font-weight: 600; margin-top: 4px; line-height: 1.4; }
    .week-sub { font-size: 0.72rem; color: #6B7685; margin-top: 4px; }
    .empty-box { border: 1px dashed #D5DAE1; border-radius: 12px; padding: 22px; text-align: center; color: #6B7685; font-size: 0.9rem; background: #F8FAFC; }
    .section-note { color: #6B7685; font-size: 0.82rem; margin: 6px 0 12px 0; }

    /* ---------- Properties table ---------- */
    .pt-table-wrap { overflow-x: auto; border: 1px solid #E3E7ED; border-radius: 12px; }
    table.pt-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
    table.pt-table th { text-align: left; background: #F8FAFC; color: #8C7B65; font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em; padding: 10px 12px; border-bottom: 1px solid #E3E7ED; white-space: nowrap; }
    table.pt-table td { padding: 10px 12px; border-bottom: 1px solid #F0F2F5; color: #1B2430; white-space: nowrap; }
    table.pt-table tr:last-child td { border-bottom: none; }
    table.pt-table a { color: #2E7D5B; font-weight: 600; text-decoration: underline; text-underline-offset: 3px; }
    .pill { display: inline-block; padding: 2px 10px; border-radius: 12px; font-size: 0.74rem; font-weight: 700; }
    .pill-ok { background: #EBF5F0; color: #2E7D5B; border: 1px solid #CDE7DB; }
    .pill-booked { background: #F7F1E6; color: #8A6A3B; border: 1px solid #E8DCC3; }
    .pt-prop-th { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em; color: #8C7B65; padding: 4px 2px; white-space: nowrap; }
    .pt-prop-td { font-size: 0.84rem; color: #1B2430; padding: 2px 2px; line-height: 1.35; }
    a.pt-prop-link { color: #2E7D5B !important; font-weight: 600; text-decoration: underline; text-underline-offset: 3px; font-size: 0.84rem; }
    .pt-prop-hr { border: none; border-top: 1px solid #F0F2F5; margin: 4px 0; }

    /* ---------- Notifications ---------- */
    .notif { display: flex; gap: 12px; align-items: flex-start; padding: 11px 14px; border: 1px solid #E3E7ED; border-radius: 12px; margin-bottom: 8px; background: #FFFFFF; }
    .notif.unread { background: #F7F4EE; border-left: 4px solid #B08D57; }
    .notif-icon { width: 30px; height: 30px; border-radius: 50%; flex-shrink: 0; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 0.95rem; }
    .notif-icon.new { background: #EBF5F0; color: #2E7D5B; }
    .notif-icon.moved { background: #F7F1E6; color: #8A6A3B; }
    .notif-icon.gone { background: #F1F4F8; color: #6B7685; }
    .notif-title { font-weight: 600; color: #0F2A4A; font-size: 0.9rem; }
    .notif-body { color: #1B2430; font-size: 0.84rem; margin-top: 1px; }
    .notif-time { color: #6B7685; font-size: 0.74rem; margin-top: 2px; }

    /* ---------- Sign-in card ---------- */
    [data-testid="stForm"] {
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-top: 3.5px solid #B08D57 !important;
        border-radius: 14px !important;
        padding: 18px 22px 12px 22px !important;
        box-shadow: 0 6px 24px rgba(15,42,74,0.07) !important;
    }
    .login-title { font-family: 'Cormorant Garamond', Georgia, serif; font-size: 1.7rem; font-weight: 700; color: #0F2A4A; margin: 4px 0 2px 0; }
    .login-sub { color: #6B7685; font-size: 0.85rem; margin-bottom: 12px; }

    /* ---------- Conversations ---------- */
    .chat-card { border: 1px solid #E3E7ED; border-radius: 12px; padding: 11px 14px 9px 14px; margin-top: 8px; background: #FFFFFF; box-shadow: 0 4px 16px rgba(15,42,74,0.04); }
    .chat-card.fresh { border-left: 4px solid #B08D57; background: #F7F4EE; }
    .chat-card.sel { border-color: #0F2A4A; box-shadow: 0 0 0 1.5px #0F2A4A; }
    .chat-name { font-weight: 700; color: #0F2A4A; font-size: 0.98rem; }
    .chat-meta { color: #6B7685; font-size: 0.78rem; margin-top: 3px; }
    .chat-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.72rem; background: #F1F4F8; color: #0F2A4A; border: 1px solid #E3E7ED; border-radius: 6px; padding: 0 6px; margin-right: 4px; }
    .tag { display: inline-block; border-radius: 10px; padding: 0 8px; font-size: 0.64rem; font-weight: 800; letter-spacing: 0.05em; margin-left: 6px; vertical-align: middle; text-transform: uppercase; }
    .tag-new { background: #B08D57; color: #FFFFFF; }
    .tag-unread { background: #0F2A4A; color: #F7F4EE; }
    .tag-err { background: #FDECEC; color: #B4443A; border: 1px solid #F3C9C6; }
    .tag-ok { background: #EBF5F0; color: #2E7D5B; border: 1px solid #CDE7DB; }
    .tag-gen { background: #F1F4F8; color: #475569; border: 1px solid #CBD5E1; }
    .chat-head { border: 1px solid #E3E7ED; border-top: 3px solid #B08D57; border-radius: 12px; padding: 12px 16px; background: #FFFFFF; margin-bottom: 12px; }
    .chat-head-title { font-family: 'Cormorant Garamond', Georgia, serif; font-size: 1.45rem; font-weight: 700; color: #0F2A4A; }
    .msg-row { display: flex; gap: 10px; margin: 12px 0; align-items: flex-end; }
    .msg-row.user { justify-content: flex-end; }
    .msg-col { max-width: 78%; min-width: 0; }
    .msg-meta { font-size: 0.7rem; color: #6B7685; margin-bottom: 3px; }
    .msg-row.user .msg-meta { text-align: right; }
    .bubble { padding: 10px 14px; border-radius: 14px; font-size: 0.88rem; line-height: 1.5; overflow-wrap: anywhere; }
    .bubble-user { background: #0F2A4A; color: #F7F4EE; border-bottom-right-radius: 4px; }
    .bubble-user a { color: #E5C98F; }
    .bubble-ai { background: #F7F4EE; color: #1B2430; border: 1px solid #E8DCC3; border-bottom-left-radius: 4px; }
    .bubble-ai a { color: #2E7D5B; font-weight: 600; }
    .bubble-err { background: #FEF2F2; color: #991B1B; border: 1px solid #FEE2E2; border-bottom-left-radius: 4px; }
    .msg-avatar { width: 30px; height: 30px; border-radius: 50%; flex-shrink: 0; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 0.8rem; }
    .av-user { background: #B08D57; color: #FFFFFF; }
    .av-ai { background: #0F2A4A; color: #E5C98F; }
    details.trace { margin-top: 5px; font-size: 0.74rem; color: #6B7685; }
    details.trace summary { cursor: pointer; font-weight: 600; }
    .trace-line { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.7rem; background: #F8FAFC; border: 1px solid #E3E7ED; border-radius: 8px; padding: 4px 8px; margin-top: 4px; overflow-wrap: anywhere; }

    @media (max-width: 900px) {
        .stat-grid { grid-template-columns: repeat(2, 1fr); }
        .week-grid { grid-template-columns: repeat(2, 1fr); }
        .hero-card { flex-direction: column; align-items: flex-start; }
        .hero-right { justify-content: flex-start; }
    }

    /* ---------- Floating Staff AI Assistant Widget (st.container key classes) ---------- */
    .st-key-staff_ai_fab {
        position: fixed !important;
        bottom: 20px !important;
        right: 20px !important;
        width: 60px !important;
        height: 60px !important;
        min-width: 60px !important;
        max-width: 60px !important;
        padding: 0 !important;
        margin: 0 !important;
        z-index: 1002 !important;
        gap: 0 !important;
    }
    .st-key-staff_ai_fab button {
        position: relative !important;
        overflow: hidden !important;
        width: 60px !important;
        height: 60px !important;
        min-height: 60px !important;
        padding: 0 !important;
        border-radius: 50% !important;
        background: #0F2A4A !important;
        border: 2px solid #B08D57 !important;
        box-shadow: 0 8px 24px rgba(15, 42, 74, 0.28) !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        line-height: 1 !important;
    }
    .st-key-staff_ai_fab button:hover {
        background: #173B66 !important;
        border-color: #D8B982 !important;
        transform: translateY(-1px);
    }
    .st-key-staff_ai_fab button,
    .st-key-staff_ai_fab button[data-testid="stBaseButton-secondary"],
    .st-key-staff_ai_fab button *,
    .st-key-staff_ai_fab button[data-testid="stBaseButton-secondary"] *,
    .st-key-staff_ai_fab button p,
    .st-key-staff_ai_fab button span {
        color: #FFFFFF !important;
        font-size: 1.35rem !important;
        font-weight: 700 !important;
        margin: 0 !important;
    }
    .st-key-staff_ai_panel {
        position: fixed !important;
        bottom: 90px !important;
        right: 20px !important;
        width: min(380px, calc(100vw - 24px)) !important;
        height: min(560px, calc(100vh - 120px)) !important;
        max-width: calc(100vw - 24px) !important;
        max-height: calc(100vh - 120px) !important;
        z-index: 1001 !important;
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        border-radius: 16px !important;
        box-shadow: 0 16px 42px rgba(15, 42, 74, 0.24) !important;
        padding: 0 !important;
        gap: 0 !important;
        overflow: hidden !important;
        display: flex !important;
        flex-direction: column !important;
    }
    [data-testid="stLayoutWrapper"]:has(> .st-key-staff_ai_header),
    .st-key-staff_ai_header {
        flex: 0 0 auto !important;
        background: #0F2A4A !important;
        border-bottom: 2px solid #B08D57 !important;
        padding: 12px 14px 14px 14px !important;
        margin: 0 !important;
        gap: 0 !important;
    }
    .st-key-staff_ai_header [data-testid="stHorizontalBlock"] {
        align-items: center !important;
        gap: 6px !important;
    }
    .st-key-staff_ai_header [data-testid="stElementContainer"],
    .st-key-staff_ai_header .stMarkdown {
        margin: 0 !important;
        padding: 0 !important;
    }
    .st-key-staff_ai_header button {
        background: rgba(255, 255, 255, 0.10) !important;
        border: 1px solid rgba(255, 255, 255, 0.22) !important;
        border-radius: 8px !important;
        min-height: 28px !important;
        height: 28px !important;
        padding: 0 6px !important;
        box-shadow: none !important;
    }
    .st-key-staff_ai_header button:hover {
        background: rgba(176, 141, 87, 0.32) !important;
        border-color: #B08D57 !important;
    }
    .st-key-staff_ai_header button,
    .st-key-staff_ai_header button[data-testid="stBaseButton-secondary"],
    .st-key-staff_ai_header button *,
    .st-key-staff_ai_header button[data-testid="stBaseButton-secondary"] *,
    .st-key-staff_ai_header button p,
    .st-key-staff_ai_header button span {
        color: #FFFFFF !important;
        font-size: 0.92rem !important;
        font-weight: 700 !important;
        margin: 0 !important;
    }
    [data-testid="stLayoutWrapper"]:has(> .st-key-staff_ai_msgs) {
        flex: 1 1 auto !important;
        min-height: 0 !important;
        display: flex !important;
        flex-direction: column !important;
        overflow: hidden !important;
    }
    .st-key-staff_ai_msgs {
        flex: 1 1 auto !important;
        min-height: 0 !important;
        display: flex !important;
        flex-direction: column !important;
        gap: 12px !important;
        overflow-y: auto !important;
        overflow-x: hidden !important;
        padding: 14px 12px !important;
        background: #FFFFFF !important;
    }
    .st-key-staff_ai_msgs > [data-testid="stElementContainer"],
    .st-key-staff_ai_msgs > .stElementContainer,
    .st-key-staff_ai_msgs > div {
        flex: 0 0 auto !important;
        margin: 0 !important;
        width: 100% !important;
    }
    .st-key-staff_ai_msgs .stMarkdown {
        margin: 0 !important;
        height: auto !important;
    }
    .st-key-staff_ai_chips {
        display: flex !important;
        flex-direction: column !important;
        align-items: flex-end !important;
        gap: 6px !important;
        margin-top: 4px !important;
        width: 100% !important;
    }
    .st-key-staff_ai_chips [data-testid="stElementContainer"],
    .st-key-staff_ai_chips .stButton {
        width: auto !important;
        max-width: 100% !important;
        display: flex !important;
        justify-content: flex-end !important;
    }
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"] {
        width: auto !important;
        max-width: 100% !important;
        min-height: 30px !important;
        height: auto !important;
        padding: 5px 12px !important;
        border-radius: 999px !important;
        background: #FFFFFF !important;
        border: 1px solid #E3E7ED !important;
        box-shadow: 0 1px 3px rgba(15, 42, 74, 0.05) !important;
        white-space: normal !important;
        text-align: right !important;
    }
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"]:hover {
        border-color: #B08D57 !important;
        background: #FAF8F4 !important;
    }
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"],
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"] *,
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"] p,
    .st-key-staff_ai_chips button[data-testid="stBaseButton-secondary"] span {
        color: #0F2A4A !important;
        font-size: 0.78rem !important;
        font-weight: 500 !important;
        line-height: 1.3 !important;
        margin: 0 !important;
    }
    [data-testid="stLayoutWrapper"]:has(> .st-key-staff_ai_input_bar),
    .st-key-staff_ai_input_bar {
        flex: 0 0 auto !important;
        background: #FFFFFF !important;
        border-top: 1px solid #E3E7ED !important;
        padding: 8px 10px !important;
        margin: 0 !important;
        gap: 0 !important;
    }
    .st-key-staff_ai_input_bar [data-testid="stForm"] {
        border: 1px solid #E3E7ED !important;
        border-radius: 12px !important;
        padding: 3px 6px !important;
        background: #FAFBFD !important;
    }
    .st-key-staff_ai_input_bar button[data-testid="stBaseButton-primaryFormSubmit"] {
        min-height: 34px !important;
        height: 34px !important;
        border-radius: 9px !important;
        padding: 0 10px !important;
        background: #0F2A4A !important;
        border: 1px solid #0F2A4A !important;
    }
    .st-key-staff_ai_input_bar button[data-testid="stBaseButton-primaryFormSubmit"] * {
        color: #FFFFFF !important;
        font-size: 0.95rem !important;
    }
    .pt-staff-head-logo {
        width: 28px;
        height: 28px;
        border-radius: 7px;
        background: #FFFFFF;
        padding: 3px;
        object-fit: contain;
        flex-shrink: 0;
    }
    .pt-staff-head-title {
        font-family: 'Cormorant Garamond', Georgia, serif;
        font-size: 1.08rem;
        font-weight: 700;
        color: #FFFFFF;
        line-height: 1.18;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    .pt-staff-head-sub {
        font-size: 0.69rem;
        color: #D8B982;
        line-height: 1.25;
        margin-top: 3px;
        padding-bottom: 2px;
    }
    .pt-staff-thread {
        display: flex;
        flex-direction: column;
        gap: 14px;
        width: 100%;
        padding-bottom: 4px;
    }
    .pt-staff-msg-user {
        display: block;
        box-sizing: border-box;
        background: #0F2A4A;
        color: #FFFFFF;
        border-radius: 12px 12px 3px 12px;
        padding: 10px 13px;
        margin: 0 0 0 28px;
        font-size: 0.82rem;
        line-height: 1.48;
        overflow-wrap: anywhere;
        word-break: break-word;
    }
    .pt-staff-msg-user * {
        color: #FFFFFF !important;
    }
    .pt-staff-msg-ai {
        display: block;
        box-sizing: border-box;
        background: #F7F4EE;
        color: #1B2430;
        border: 1px solid #E3E7ED;
        border-radius: 12px 12px 12px 3px;
        padding: 10px 13px;
        margin: 0 28px 0 0;
        font-size: 0.82rem;
        line-height: 1.48;
        overflow-wrap: anywhere;
        word-break: break-word;
    }
    .pt-staff-typing {
        color: #6B7685;
        font-style: italic;
    }
    .pt-staff-greet-head {
        display: flex;
        align-items: center;
        gap: 7px;
        margin-bottom: 4px;
        font-weight: 700;
        color: #0F2A4A;
        font-size: 0.78rem;
    }
    .pt-staff-greet-badge {
        width: 20px;
        height: 20px;
        border-radius: 50%;
        background: #FFFFFF;
        border: 1px solid #E3E7ED;
        padding: 2px;
        object-fit: contain;
        flex-shrink: 0;
    }
    .pt-staff-greet-badge-txt {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 20px;
        height: 20px;
        border-radius: 50%;
        background: #0F2A4A;
        color: #FFFFFF;
        font-size: 0.62rem;
        font-weight: 700;
        flex-shrink: 0;
    }
    @media (max-width: 640px) {
        .st-key-staff_ai_fab {
            right: 12px !important;
            bottom: 14px !important;
        }
        .st-key-staff_ai_panel {
            right: 12px !important;
            bottom: 84px !important;
            width: calc(100vw - 24px) !important;
            height: min(520px, calc(100vh - 104px)) !important;
            max-height: calc(100vh - 104px) !important;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# Small helpers
# ==============================================================================

def fmt_time(t: str) -> str:
    """'14:00' -> '2:00 PM'."""
    try:
        d = datetime.strptime(str(t).strip(), "%H:%M")
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    except Exception:
        return str(t)


def fmt_date(date_str: str) -> str:
    """'2026-11-24' -> 'Tue 24 Nov'."""
    try:
        d = datetime.strptime(str(date_str).strip(), "%Y-%m-%d")
        return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"
    except Exception:
        return str(date_str)


def is_off(sched: str) -> bool:
    s = (sched or "").strip()
    return (not s) or s.lower() == "off" or "-" not in s


def fmt_hours(sched: str) -> str:
    """'10:00-19:00' -> '10:00 AM - 7:00 PM' (or 'Off')."""
    if is_off(sched):
        return "Off"
    a, b = sched.strip().split("-", 1)
    return f"{fmt_time(a)} - {fmt_time(b)}"


def hours_count(sched: str) -> int:
    """Number of one-hour slots in a working window."""
    try:
        a, b = sched.strip().split("-", 1)
        return max(0, int(b.split(":")[0]) - int(a.split(":")[0]))
    except Exception:
        return 0


def env_key(agent_name: str) -> str:
    """Hamza -> ADMIN_PASS_HAMZA"""
    return "ADMIN_PASS_" + re.sub(r"[^A-Z0-9]+", "_", agent_name.strip().upper())


def _get_owner_password() -> str:
    return (os.getenv("SUPER_ADMIN_PASS") or os.getenv("ADMIN_PASS_OWNER") or "").strip()


def _load_agent_auth() -> Dict[str, Dict[str, str]]:
    if not AGENT_AUTH_FILE.exists():
        return {}
    try:
        data = json.loads(AGENT_AUTH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_agent_password(agent_name: str, password: str) -> None:
    clean_name = agent_name.strip().lower()
    if not clean_name or not password:
        return
    auth = _load_agent_auth()
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    auth[clean_name] = {"salt": salt, "hash": digest}
    AGENT_AUTH_FILE.write_text(json.dumps(auth, indent=2), encoding="utf-8")


def _verify_agent_password(
    agent_name: str,
    password: str,
    agent_row: Optional[Dict[str, Any]] = None,
) -> tuple[bool, str]:
    """Verify active agent password: env ADMIN_PASS_<AGENT> first, then agent_auth.json fallback."""
    if agent_row is not None and not is_agent_active(agent_row):
        return False, "This agent account is currently deactivated. Contact the Super Admin."

    expected = os.getenv(env_key(agent_name), "")
    if expected:
        if hmac.compare_digest(password.encode("utf-8"), expected.encode("utf-8")):
            return True, ""
        return False, "Wrong password. Please try again."

    rec = _load_agent_auth().get(agent_name.strip().lower())
    if isinstance(rec, dict) and rec.get("salt") and rec.get("hash"):
        cand = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            str(rec["salt"]).encode("utf-8"),
            120_000,
        ).hex()
        if hmac.compare_digest(cand.encode("utf-8"), str(rec["hash"]).encode("utf-8")):
            return True, ""
        return False, "Wrong password. Please try again."

    return False, f"No password is set for {agent_name} yet. Add {env_key(agent_name)} to the .env file."


def covers(areas_text: str, prop_area: str) -> bool:
    """Same matching rule as agent.agents_for_area(): does this agent's area list cover the property's area?"""
    target = str(prop_area).strip().lower()
    areas = [x.strip().lower() for x in str(areas_text).split(";") if x.strip()]
    return any(target == x or target in x or x in target for x in areas)


def slot_datetime(s: Dict[str, str]) -> Optional[datetime]:
    try:
        return datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M")
    except Exception:
        return None


def load_log() -> List[Dict[str, str]]:
    """History file written by the customer app (one line per booking, reschedule, cancel)."""
    try:
        if not VIEWINGS_LOG_CSV.exists():
            return []
        with open(VIEWINGS_LOG_CSV, mode="r", newline="", encoding="utf-8") as f:
            return [dict(r) for r in csv.DictReader(f)]
    except Exception:
        return []


def load_seen() -> Dict[str, str]:
    try:
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_seen(data: Dict[str, str]) -> None:
    try:
        SEEN_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def empty_box(text: str) -> None:
    st.markdown(f'<div class="empty-box">{esc(text)}</div>', unsafe_allow_html=True)



# ==============================================================================
# Conversations (customer chats saved by app.py)
# ==============================================================================

def load_chat_seen(agent_name: str) -> Dict[str, int]:
    """{chat_id: number of messages this agent had already seen}"""
    try:
        raw = json.loads(CHAT_SEEN_FILE.read_text(encoding="utf-8"))
        return {k: int(v) for k, v in raw.get(agent_name, {}).items()}
    except Exception:
        return {}


def save_chat_seen(agent_name: str, seen: Dict[str, int]) -> None:
    try:
        try:
            raw = json.loads(CHAT_SEEN_FILE.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        raw[agent_name] = seen
        CHAT_SEEN_FILE.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    except Exception:
        pass


def chat_state(chat: Dict[str, Any], seen: Dict[str, int]) -> str:
    """'new' = never opened, 'unread' = opened before but has newer messages, 'read' = nothing new."""
    cid = chat.get("chat_id", "")
    if cid not in seen:
        return "new"
    return "unread" if int(chat.get("message_count", 0)) > seen[cid] else "read"


def chat_title(chat: Dict[str, Any]) -> str:
    return (chat.get("customer_name") or "").strip() or "Guest"


def short_time(ts: str) -> str:
    """'2026-11-30 20:30:05' -> '11-30 20:30'"""
    return str(ts)[5:16]


def rich_text(text: str) -> str:
    """Safe HTML for a chat message: escape first, then allow links, **bold** and line breaks."""
    t = esc(str(text))
    t = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
        t,
    )
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return t.replace("\n", "<br>")


def _load_property_areas_map() -> Dict[str, str]:
    try:
        return {
            str(p["property_id"]).strip(): str(p["area"]).strip()
            for p in load_properties()
            if str(p.get("property_id", "")).strip() and str(p.get("area", "")).strip()
        }
    except Exception:
        return {}


def _agent_areas_text(agent_name: str) -> str:
    try:
        for a in load_agents():
            if a.get("agent_name", "").strip() == agent_name:
                return str(a.get("areas", ""))
    except Exception:
        pass
    return ""


def load_visible_chats(
    areas_text: str,
    chats: Optional[List[Dict[str, Any]]] = None,
    prop_area_by_id: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Single source of truth for chats visible to an agent covering areas_text."""
    all_chats = load_chats() if chats is None else chats
    if prop_area_by_id is None:
        prop_area_by_id = _load_property_areas_map()
    visible: List[Dict[str, Any]] = []
    for c in all_chats:
        c_areas = chat_areas(c, prop_area_by_id)
        if not c_areas or any(covers(areas_text, a) for a in c_areas):
            visible.append(c)
    return visible


def open_chat(agent_name: str, chat_id: str, areas_text: Optional[str] = None) -> None:
    """Button callback: select a chat only if it is in this agent's visible list."""
    allowed_areas = _agent_areas_text(agent_name) if areas_text is None else areas_text
    allowed_ids = {c.get("chat_id", "") for c in load_visible_chats(allowed_areas)}
    if chat_id in allowed_ids:
        st.session_state.sel_chat = chat_id
    else:
        st.session_state.pop("sel_chat", None)


def render_chat_card(
    chat: Dict[str, Any],
    state: str,
    selected: bool,
    is_general: bool = False,
    usage_info: Optional[Dict[str, Any]] = None,
) -> str:
    tags = ""
    if state == "new":
        tags += '<span class="tag tag-new">New chat</span>'
    elif state == "unread":
        tags += '<span class="tag tag-unread">New messages</span>'
    if is_general:
        tags += '<span class="tag tag-gen">General</span>'
    if any(a.get("kind") == "booked" and a.get("ok") == "yes" for a in chat.get("actions", [])):
        tags += '<span class="tag tag-ok">Booked</span>'
    if chat.get("had_error"):
        tags += '<span class="tag tag-err">AI error</span>'
    props = ", ".join("P" + esc(p) for p in chat.get("properties", [])) or "no property yet"
    n = int(chat.get("message_count", 0))
    usage_badge = format_chat_usage_badge(usage_info)
    usage_line = f'{esc(usage_badge["tokens_text"])} &middot; {esc(usage_badge["cost_text"])}'
    classes = "chat-card" + (" fresh" if state != "read" else "") + (" sel" if selected else "")
    return (
        f'<div class="{classes}"><div class="chat-name">{esc(chat_title(chat))}{tags}</div>'
        f'<div class="chat-meta"><span class="chat-id">{esc(chat.get("chat_id", ""))}</span>'
        f'{n} message{"s" if n != 1 else ""} &middot; {props}</div>'
        f'<div class="chat-meta">Last activity {esc(short_time(chat.get("last_activity", "")))}</div>'
        f'<div class="chat-meta">AI Usage: {usage_line}</div></div>'
    )


def render_transcript(chat: Dict[str, Any], usage_info: Optional[Dict[str, Any]] = None) -> None:
    """One person's whole conversation, top to bottom."""
    who = chat_title(chat)
    chips = ""
    for a in chat.get("actions", []):
        good = a.get("ok") == "yes"
        chips += (
            f'<span class="slot-chip{"" if good else " slot-chip-off"}">'
            f'{esc(a.get("kind", ""))}{" (failed)" if not good else ""} &middot; P{esc(a.get("property_id", ""))}</span>'
        )
    props = ", ".join("#" + esc(p) for p in chat.get("properties", [])) or "none yet"
    usage_badge = format_chat_usage_badge(usage_info)
    st.markdown(
        '<div class="chat-head">'
        f'<div class="chat-head-title">Conversation with {esc(who)}</div>'
        f'<div class="chat-meta"><span class="chat-id">{esc(chat.get("chat_id", ""))}</span>'
        f'started {esc(chat.get("started_at", ""))} &middot; {int(chat.get("message_count", 0))} messages</div>'
        f'<div class="chat-meta">Properties discussed: {props}</div>'
        f'<div class="chat-meta">AI Usage: <b>{esc(usage_badge["tokens_text"])}</b> &middot; '
        f'{esc(usage_badge["cost_text"])}</div>'
        + (f'<div style="margin-top:6px">{chips}</div>' if chips else "")
        + "</div>",
        unsafe_allow_html=True,
    )

    parts: List[str] = []
    for m in chat.get("messages", []):
        t = str(m.get("time", ""))[11:16]
        if m.get("role") == "user":
            parts.append(
                '<div class="msg-row user"><div class="msg-col">'
                f'<div class="msg-meta">{esc(who)} &middot; {esc(t)}</div>'
                f'<div class="bubble bubble-user">{rich_text(m.get("content", ""))}</div></div>'
                f'<div class="msg-avatar av-user">{esc(who[:1].upper())}</div></div>'
            )
            continue
        is_err = bool(m.get("error"))
        trace = ""
        tools = m.get("tools", [])
        if tools:
            lines = "".join(
                f'<div class="trace-line">{esc(tl.get("name", ""))}('
                f'{esc(", ".join(f"{k}={v}" for k, v in tl.get("args", {}).items()))})'
                f' &rarr; {esc(tl.get("summary", "") or tl.get("status", ""))}</div>'
                for tl in tools
            )
            trace = f'<details class="trace"><summary>What the assistant checked ({len(tools)})</summary>{lines}</details>'
        tag = '<span class="tag tag-err">AI error</span>' if is_err else ""
        parts.append(
            '<div class="msg-row"><div class="msg-avatar av-ai">PT</div><div class="msg-col">'
            f'<div class="msg-meta">Assistant{tag} &middot; {esc(t)}</div>'
            f'<div class="bubble {"bubble-err" if is_err else "bubble-ai"}">{rich_text(m.get("content", ""))}</div>'
            f"{trace}</div></div>"
        )
    st.markdown("".join(parts), unsafe_allow_html=True)


@st.fragment(run_every=CHAT_REFRESH_SECONDS)
def render_conversations(agent_name: str, areas_text: Optional[str] = None) -> None:
    """Whole Conversations tab. Only this block re-runs every few seconds, so new chats appear by themselves."""
    allowed_areas = _agent_areas_text(agent_name) if areas_text is None else areas_text
    prop_area_by_id = _load_property_areas_map()
    chats = load_visible_chats(allowed_areas, prop_area_by_id=prop_area_by_id)
    by_id = {c.get("chat_id", ""): c for c in chats}
    seen = load_chat_seen(agent_name)

    # Only a visible chat can be open or marked as seen
    sel = st.session_state.get("sel_chat")
    if sel not in by_id:
        st.session_state.pop("sel_chat", None)
        sel = None
    elif seen.get(sel) != int(by_id[sel].get("message_count", 0)):
        seen[sel] = int(by_id[sel].get("message_count", 0))
        save_chat_seen(agent_name, seen)
    states = {c.get("chat_id", ""): chat_state(c, seen) for c in chats}

    st.markdown(
        '<div class="section-note">Every customer chat is saved on its own, with its own ID, so you always see '
        'one person\'s conversation at a time. A gold <b>New chat</b> tag means nobody has opened it yet.</div>',
        unsafe_allow_html=True,
    )
    flt = st.radio(
        "Show", ["All", "New & unread", "Booked", "AI error"],
        horizontal=True, label_visibility="collapsed", key="chat_filter",
    )

    def keep(c: Dict[str, Any]) -> bool:
        if flt == "New & unread":
            return states[c.get("chat_id", "")] != "read"
        if flt == "Booked":
            return any(a.get("kind") == "booked" and a.get("ok") == "yes" for a in c.get("actions", []))
        if flt == "AI error":
            return bool(c.get("had_error"))
        return True

    shown = [c for c in chats if keep(c)]
    rate_info = resolve_usd_to_pkr()
    usage_by_chat = summarize_chat_usage(usd_to_pkr=rate_info.get("rate"))
    left, right = st.columns([1, 1.7], gap="medium")

    with left:
        st.caption(f"{len(shown)} conversation(s) · refreshes every {CHAT_REFRESH_SECONDS} seconds")
        with st.container(height=640, border=False):
            if not shown:
                empty_box("No chats here yet. When a customer starts a chat in the customer app it will show up.")
            for c in shown:
                cid = c.get("chat_id", "")
                is_gen = not chat_areas(c, prop_area_by_id)
                st.markdown(
                    render_chat_card(c, states[cid], cid == sel, is_general=is_gen, usage_info=usage_by_chat.get(cid)),
                    unsafe_allow_html=True,
                )
                st.button(
                    "Open chat", key=f"open_{cid}", use_container_width=True,
                    on_click=open_chat, args=(agent_name, cid, allowed_areas),
                )

    with right:
        with st.container(height=700, border=False):
            if sel in by_id:
                render_transcript(by_id[sel], usage_info=usage_by_chat.get(sel))
            else:
                empty_box("Pick a conversation on the left to read it.")


def open_followup(agent_name: str, followup_id: str, areas_text: Optional[str] = None) -> None:
    """Select a follow-up item only if it is in this agent's area-filtered list."""
    allowed_areas = _agent_areas_text(agent_name) if areas_text is None else areas_text
    allowed_ids = {r.get("followup_id", "") for r in load_visible_followups(allowed_areas)}
    if followup_id in allowed_ids:
        st.session_state.sel_followup = followup_id
    else:
        st.session_state.pop("sel_followup", None)


def render_followups(agent_name: str, areas_text: Optional[str] = None) -> None:
    """Follow-ups tab: area-filtered human approval queue and manual send list."""
    allowed_areas = _agent_areas_text(agent_name) if areas_text is None else areas_text
    visible = load_visible_followups(allowed_areas)
    by_id = {r.get("followup_id", ""): r for r in visible}

    sel_fu = st.session_state.get("sel_followup")
    if sel_fu not in by_id:
        st.session_state.pop("sel_followup", None)

    pending = [r for r in visible if r.get("status") == "pending_approval"]
    manual_ready = [r for r in visible if r.get("status") == "approved_manual"]
    check_manual = [r for r in visible if r.get("status") == "send_unknown"]

    st.markdown(
        '<div class="section-note">Customers who went silent after seeing properties in your areas. '
        'Review or edit the draft before approving it.</div>',
        unsafe_allow_html=True,
    )

    if not pending and not manual_ready and not check_manual:
        empty_box("No follow-ups pending approval or waiting to be sent manually in your areas.")
        return

    for item in pending:
        fid = item.get("followup_id", "")
        cname = item.get("customer_name") or "Guest"
        areas_lbl = item.get("areas", "")
        channel = item.get("channel") or "web"
        with st.container(border=True):
            st.markdown(
                f'<div class="booking-top">'
                f'<span class="booking-name">{esc(cname)}</span>'
                f'<span class="booking-prop">{esc(fid)} &middot; {esc(channel)}</span></div>'
                f'<div class="booking-meta">Areas: {esc(areas_lbl)} &middot; Drafted {esc(short_time(item.get("created_at", "")))}</div>',
                unsafe_allow_html=True,
            )
            chat = get_chat_by_id(item.get("chat_id", ""))
            last_msgs = (chat.get("messages") or [])[-3:] if chat else []
            if last_msgs:
                snippets = "".join(
                    f'<div class="trace-line"><b>{"Customer" if m.get("role") == "user" else "Assistant"}:</b> '
                    f'{esc(guards.redact(m.get("content", "")))}</div>'
                    for m in last_msgs
                )
                st.markdown(f'<div class="trace"><b>Where they left off</b>{snippets}</div>', unsafe_allow_html=True)

            edited = st.text_area(
                "Follow-up draft",
                value=item.get("draft", ""),
                key=f"fu_draft_{fid}",
                label_visibility="collapsed",
            )
            b1, b2, _ = st.columns([1.4, 1.1, 3.5])
            with b1:
                if st.button("Approve & send", key=f"fu_app_{fid}", type="primary", use_container_width=True):
                    ok, msg = approve_followup(fid, edited, agent_name, areas_text=allowed_areas)
                    if not ok:
                        st.error(msg)
                    else:
                        st.rerun()
            with b2:
                if st.button("Reject", key=f"fu_rej_{fid}", use_container_width=True):
                    ok, msg = reject_followup(fid, agent_name, areas_text=allowed_areas)
                    if not ok:
                        st.error(msg)
                    else:
                        st.rerun()

    if manual_ready:
        st.markdown("#### Ready to send manually")
        for item in manual_ready:
            fid = item.get("followup_id", "")
            cname = item.get("customer_name") or "Guest"
            text_out = item.get("final_text") or item.get("draft") or ""
            st.markdown(
                '<div class="booking-card">'
                '<div class="booking-top">'
                f'<span class="booking-name">{esc(cname)}</span>'
                f'<span class="tag tag-ok">Ready to send manually</span></div>'
                f'<div class="booking-meta">{esc(fid)} &middot; {esc(item.get("areas", ""))} &middot; {esc(item.get("channel") or "web")}</div>'
                f'<div style="margin-top:8px;font-size:0.9rem;color:#1B2430;">{esc(text_out)}</div>'
                '</div>',
                unsafe_allow_html=True,
            )

    if check_manual:
        st.markdown("#### Check manually")
        for item in check_manual:
            fid = item.get("followup_id", "")
            cname = item.get("customer_name") or "Guest"
            text_out = item.get("final_text") or item.get("draft") or ""
            st.markdown(
                '<div class="booking-card">'
                '<div class="booking-top">'
                f'<span class="booking-name">{esc(cname)}</span>'
                '<span class="tag tag-err">Check manually</span></div>'
                f'<div class="booking-meta">{esc(fid)} &middot; {esc(item.get("areas", ""))} &middot; {esc(item.get("channel") or "web")} &middot; {esc(item.get("reason", ""))}</div>'
                f'<div style="margin-top:8px;font-size:0.9rem;color:#1B2430;">{esc(text_out)}</div>'
                '</div>',
                unsafe_allow_html=True,
            )


# ==============================================================================
# Sign in
# ==============================================================================

def render_login(agents: List[Dict[str, Any]]) -> None:
    logo = f'<div class="hero-logo-wrap"><img src="{LOGO_URI}"></div>' if LOGO_URI else ""
    st.markdown(
        '<div class="hero-card"><div class="hero-main">'
        f'{logo}<div class="hero-left">'
        '<div class="hero-eyebrow">Prime Time Properties</div>'
        '<div class="hero-title">Agent Console</div>'
        '<div class="hero-gold-line"></div>'
        '</div></div></div>',
        unsafe_allow_html=True,
    )
    _, mid, _ = st.columns([1, 1.3, 1])
    with mid:
        st.markdown(
            '<div class="login-title">Sign in</div>'
            '<div class="login-sub">Use your own password. You will only see your own dashboard.</div>',
            unsafe_allow_html=True,
        )
        with st.form("login_form"):
            options = [OWNER_ACCOUNT] + [a["agent_name"].strip() for a in agents]
            name = st.selectbox("Account", options)
            password = st.text_input("Password", type="password")
            go = st.form_submit_button("Sign in", type="primary", use_container_width=True)

        if go:
            now = time.time()
            locked_until = st.session_state.get("lock_until", 0)
            if locked_until > now:
                st.error(f"Too many wrong attempts. Please wait {int(locked_until - now) + 1} seconds.")
                return

            if name == OWNER_ACCOUNT:
                owner_pass = _get_owner_password()
                if not owner_pass:
                    st.error("No Super Admin password is set. Add SUPER_ADMIN_PASS or ADMIN_PASS_OWNER to .env / Secrets.")
                    return
                if hmac.compare_digest(password.encode("utf-8"), owner_pass.encode("utf-8")):
                    st.session_state.admin_agent = OWNER_ACCOUNT
                    st.session_state.fail_count = 0
                    st.rerun()
                else:
                    fails = st.session_state.get("fail_count", 0) + 1
                    st.session_state.fail_count = fails
                    if fails >= MAX_FAILS:
                        st.session_state.lock_until = now + LOCK_SECONDS
                        st.session_state.fail_count = 0
                        st.error(f"Too many wrong attempts. Sign-in is locked for {LOCK_SECONDS} seconds.")
                    else:
                        st.error("Wrong password. Please try again.")
                return

            agent_row = next((a for a in agents if a["agent_name"].strip() == name), None)
            ok, err_msg = _verify_agent_password(name, password, agent_row)
            if ok:
                st.session_state.admin_agent = name
                st.session_state.pop("sel_chat", None)
                st.session_state.pop("sel_followup", None)
                st.session_state.fail_count = 0
                st.rerun()
            elif agent_row is not None and not is_agent_active(agent_row):
                st.error(err_msg)
            elif "No password is set" in err_msg:
                st.error(err_msg)
            else:
                fails = st.session_state.get("fail_count", 0) + 1
                st.session_state.fail_count = fails
                if fails >= MAX_FAILS:
                    st.session_state.lock_until = now + LOCK_SECONDS
                    st.session_state.fail_count = 0
                    st.error(f"Too many wrong attempts. Sign-in is locked for {LOCK_SECONDS} seconds.")
                else:
                    st.error(err_msg)


# ==============================================================================
# Dashboard
# ==============================================================================

def _clear_edit_prop_dialog() -> None:
    """Close Edit Property dialog and clear all property-edit widget state so stale values never leak."""
    st.session_state.pop("active_edit_prop_dialog", None)
    for k in list(st.session_state.keys()):
        if k.startswith((
            "edit_price_",
            "edit_beds_",
            "edit_baths_",
            "edit_size_",
            "edit_status_",
            "edit_zameen_",
            "edit_pending_booked_confirm_",
            "edit_rem_",
        )):
            st.session_state.pop(k, None)
        elif k.startswith("edit_upload_ver_"):
            st.session_state[k] = int(st.session_state.get(k, 0)) + 1


def _clear_add_prop_dialog() -> None:
    """Close Add Property dialog and clear add-form state + submit token so dismissed/completed drafts never leak."""
    st.session_state.pop("active_add_prop_dialog", None)
    for k in (
        "add_prop_submit_token",
        "add_prop_listing",
        "add_prop_type",
        "add_prop_area",
        "add_prop_price",
        "add_prop_size",
        "add_prop_beds",
        "add_prop_baths",
        "add_prop_zameen",
    ):
        st.session_state.pop(k, None)
    st.session_state["add_upload_ver"] = int(st.session_state.get("add_upload_ver", 0)) + 1


@st.dialog("Add Property", width="large", dismissible=True, on_dismiss=_clear_add_prop_dialog)
def _render_add_property_dialog(agent_name: str, areas: List[str]) -> None:
    """Render large modal form for an active agent to publish a new property directly in their areas."""
    if not areas:
        _clear_add_prop_dialog()
        st.error("No assigned areas found for your account.")
        return

    st.markdown(
        '<div class="booking-card">'
        '<div class="booking-top">'
        f'<span class="booking-name">Publish New Property</span>'
        f'<span class="booking-prop">Agent: {esc(agent_name)}</span></div>'
        '<div class="booking-meta">Published immediately as Available with a unique Property ID. '
        'Only your assigned areas are selectable.</div>'
        '</div>',
        unsafe_allow_html=True,
    )

    c1, c2 = st.columns(2)
    with c1:
        listing_val = st.selectbox(
            "Listing *",
            ["rent", "sale"],
            format_func=lambda x: x.title(),
            key="add_prop_listing",
        )
        area_val = st.selectbox("Area *", areas, key="add_prop_area")
        st.text_input("Price (PKR) *", key="add_prop_price")
        st.text_input("Bedrooms (0+ for plots)", key="add_prop_beds")
    with c2:
        type_val = st.selectbox(
            "Property Type *",
            ["flat", "house", "portion", "plot"],
            format_func=lambda x: x.title(),
            key="add_prop_type",
        )
        st.text_input("Size (sq ft) *", key="add_prop_size")
        bath_hint = "0+ allowed for plots" if str(type_val).lower() == "plot" else "1+ required"
        st.text_input(f"Bathrooms ({bath_hint}) *", key="add_prop_baths")

    st.text_input(
        "Zameen.com URL (optional, https://www.zameen.com/...)",
        key="add_prop_zameen",
    )

    add_up_ver = int(st.session_state.get("add_upload_ver", 0))
    uploaded_photos = st.file_uploader(
        "Photos (optional, JPG/PNG only, max 5 MB each, up to 6 total)",
        type=["jpg", "jpeg", "png"],
        accept_multiple_files=True,
        key=f"add_prop_upload_{add_up_ver}",
    )

    pub_col, close_col, _ = st.columns([1.6, 1.1, 4.3])
    with pub_col:
        if st.button("Publish Property", type="primary", key="add_prop_submit_btn", use_container_width=True):
            if not st.session_state.get("add_prop_submit_token"):
                st.session_state["add_prop_submit_token"] = secrets.token_hex(8)
            new_items = [
                {"name": up_f.name, "data": up_f.getvalue()}
                for up_f in (uploaded_photos or [])
            ]
            res = add_property_by_agent(
                agent_name=agent_name,
                listing=listing_val,
                prop_type=type_val,
                area=area_val,
                price_pkr=st.session_state.get("add_prop_price", ""),
                size_sqft=st.session_state.get("add_prop_size", ""),
                bedrooms=st.session_state.get("add_prop_beds", ""),
                bathrooms=st.session_state.get("add_prop_baths", ""),
                photos=new_items,
                submit_token=st.session_state.get("add_prop_submit_token"),
                listing_url=st.session_state.get("add_prop_zameen", ""),
            )
            if res.get("status") == "success":
                _clear_add_prop_dialog()
                st.session_state["agent_prop_edit_notice"] = res.get("message", "Property published.")
                st.rerun()
            else:
                st.error(res.get("message", "Could not publish property."))
    with close_col:
        if st.button("Close", key="add_prop_close_btn", use_container_width=True):
            _clear_add_prop_dialog()
            st.rerun()


@st.dialog("Edit Property", width="large", dismissible=True, on_dismiss=_clear_edit_prop_dialog)
def _render_edit_property_dialog(agent_name: str, my_props: List[Dict[str, Any]]) -> None:
    """Render large modal editor for an area-scoped property with safe save/error state handling."""
    dlg = st.session_state.get("active_edit_prop_dialog")
    active_pid = str((dlg or {}).get("property_id", "")).strip()
    edit_prop = next(
        (p for p in my_props if str(p.get("property_id", "")).strip() == active_pid),
        None,
    )
    if edit_prop is None:
        _clear_edit_prop_dialog()
        st.error("Property not found in your assigned areas.")
        return

    epid = str(edit_prop["property_id"]).strip()
    ro_area = str(edit_prop.get("area", ""))
    ro_type = str(edit_prop.get("type", "")).strip().lower()
    ro_listing = str(edit_prop.get("listing", "")).strip().lower()
    ro_status = str(edit_prop.get("status", "")).strip().lower()

    st.markdown(
        '<div class="booking-card">'
        '<div class="booking-top">'
        f'<span class="booking-name">Editing Property #{esc(epid)}</span>'
        f'<span class="booking-prop">{esc(ro_listing.title())} &middot; {esc(ro_status.title())}</span></div>'
        f'<div class="booking-meta">Read-only: ID #{esc(epid)} &middot; Area: {esc(ro_area)} &middot; '
        f'Type: {esc(ro_type.title())} &middot; Listing: {esc(ro_listing.title())}</div>'
        '</div>',
        unsafe_allow_html=True,
    )

    price_key = f"edit_price_{epid}"
    beds_key = f"edit_beds_{epid}"
    baths_key = f"edit_baths_{epid}"
    size_key = f"edit_size_{epid}"
    status_key = f"edit_status_{epid}"
    zameen_key = f"edit_zameen_{epid}"
    confirm_key = f"edit_pending_booked_confirm_{epid}"
    if price_key not in st.session_state:
        st.session_state[price_key] = str(edit_prop.get("price_pkr", "") or "")
    if beds_key not in st.session_state:
        st.session_state[beds_key] = str(edit_prop.get("bedrooms", "") if edit_prop.get("bedrooms", "") is not None else "")
    if baths_key not in st.session_state:
        raw_bath = edit_prop.get("bathrooms", "")
        st.session_state[baths_key] = "" if raw_bath in (None, "") else str(raw_bath)
    if size_key not in st.session_state:
        raw_size = edit_prop.get("size_sqft", "")
        st.session_state[size_key] = "" if raw_size in (None, "") else str(raw_size)
    if status_key not in st.session_state:
        st.session_state[status_key] = ro_status if ro_status in ("available", "booked") else "available"
    if zameen_key not in st.session_state:
        st.session_state[zameen_key] = str(edit_prop.get("listing_url", "") or "")

    f1, f2 = st.columns(2)
    with f1:
        st.text_input("Price (PKR) *", key=price_key)
        bath_help = "Optional if currently blank; 0 allowed for plots" if ro_type == "plot" else "Optional if currently blank; 1+ when entered"
        st.text_input(f"Bathrooms ({bath_help})", key=baths_key)
        st.selectbox(
            "Status *",
            ["available", "booked"],
            format_func=lambda s: s.title(),
            key=status_key,
        )
    with f2:
        bed_label = "Bedrooms (0+ for plots)" if ro_type == "plot" else "Bedrooms (1+)"
        st.text_input(bed_label, key=beds_key)
        st.text_input("Size (sq ft, optional if currently blank)", key=size_key)
        st.text_input(
            "Zameen.com URL (optional, https://www.zameen.com/...)",
            key=zameen_key,
        )

    photo_entries = list_property_photo_entries(edit_prop)
    if photo_entries:
        st.markdown("**Current Photos** (check any photo to remove)")
        p_cols = st.columns(min(3, len(photo_entries)))
        for idx_p, p_entry in enumerate(photo_entries):
            with p_cols[idx_p % 3]:
                st.image(p_entry["thumb_path"], use_container_width=True)
                st.checkbox(
                    f"Remove {p_entry['filename']}",
                    key=f"edit_rem_{epid}_{p_entry['filename']}",
                )
    else:
        st.caption("No saved photos yet for this property.")

    up_ver = int(st.session_state.get(f"edit_upload_ver_{epid}", 0))
    uploaded_photos = st.file_uploader(
        "Add photos (JPG/PNG only, max 5 MB each, up to 6 total)",
        type=["jpg", "jpeg", "png"],
        accept_multiple_files=True,
        key=f"edit_upload_{epid}_{up_ver}",
    )

    def _submit_edit(confirm_with_viewings: bool) -> None:
        rem_names = [
            p_entry["filename"]
            for p_entry in photo_entries
            if st.session_state.get(f"edit_rem_{epid}_{p_entry['filename']}", False)
        ]
        new_items = [
            {"name": up_f.name, "data": up_f.getvalue()}
            for up_f in (uploaded_photos or [])
        ]
        res = update_property_by_agent(
            agent_name=agent_name,
            property_id=epid,
            price_pkr=st.session_state.get(price_key, ""),
            bedrooms=st.session_state.get(beds_key, ""),
            bathrooms=st.session_state.get(baths_key, ""),
            size_sqft=st.session_state.get(size_key, ""),
            new_photos=new_items,
            remove_photo_names=rem_names,
            status=st.session_state.get(status_key, ro_status),
            listing_url=st.session_state.get(zameen_key, ""),
            confirm_booked_with_viewings=confirm_with_viewings,
        )
        if res.get("status") == "success":
            _clear_edit_prop_dialog()
            st.session_state["agent_prop_edit_notice"] = res.get("message", f"Updated Property #{epid}.")
            st.rerun()
        elif res.get("status") == "confirm_needed":
            st.session_state[confirm_key] = res.get("upcoming_viewings", [])
        else:
            st.session_state.pop(confirm_key, None)
            st.error(res.get("message", "Could not update property."))

    save_col, cancel_col, _ = st.columns([1.5, 1.1, 4.4])
    with save_col:
        if st.button("Save Changes", type="primary", key=f"edit_save_{epid}", use_container_width=True):
            _submit_edit(confirm_with_viewings=False)
    with cancel_col:
        if st.button("Close", key=f"edit_close_{epid}", use_container_width=True):
            _clear_edit_prop_dialog()
            st.rerun()

    pending_viewings = st.session_state.get(confirm_key)
    if pending_viewings and st.session_state.get(status_key) == "booked":
        lines = [
            f"- **{uv.get('customer_name', '')}** · {uv.get('viewing_time', '')} (Agent: {uv.get('agent_name', '')})"
            for uv in pending_viewings
        ]
        st.warning(
            f"Property #{epid} has **{len(pending_viewings)} upcoming viewing(s)**:\n\n"
            + "\n".join(lines)
            + "\n\nMarking this property as **Booked** will hide it from new searches and block new viewings, "
            "**and existing upcoming viewings will NOT be cancelled.**"
        )
        conf_col, _ = st.columns([2.2, 4.8])
        with conf_col:
            if st.button("Confirm: Mark as Booked", type="primary", key=f"edit_confirm_booked_{epid}", use_container_width=True):
                _submit_edit(confirm_with_viewings=True)


def render_dashboard(agent_name: str, agents: List[Dict[str, Any]]) -> None:
    me = next((a for a in agents if a["agent_name"].strip() == agent_name), None)
    if me is None:
        st.session_state.pop("admin_agent", None)
        st.rerun()
        return

    now = datetime.now()
    today = now.date()
    areas = [x.strip() for x in me["areas"].split(";") if x.strip()]

    # Make sure the next 14 days of slots exist (same call the customer app makes)
    try:
        ensure_slots(14)
    except Exception:
        pass

    all_slots = load_slots()
    my_slots = [s for s in all_slots if s.get("agent_name", "").strip().lower() == agent_name.lower()]

    # ONLY the properties in this agent's own areas
    props_all = load_properties()
    my_props = [p for p in props_all if covers(me["areas"], p["area"])]
    prop_by_id = {str(p["property_id"]).strip(): p for p in props_all}

    # Upcoming bookings of this agent
    upcoming = []
    for s in my_slots:
        if str(s.get("status", "")).strip().lower() != "booked":
            continue
        dt = slot_datetime(s)
        if dt and dt > now:
            upcoming.append((dt, s))
    upcoming.sort(key=lambda x: x[0])

    # Notifications (from the history file), newest first
    events = [e for e in load_log() if e.get("agent_name", "").strip().lower() == agent_name.lower()]
    events.sort(key=lambda e: e.get("logged_at", ""), reverse=True)
    seen = load_seen()
    last_seen = seen.get(agent_name, "")
    unread = [e for e in events if e.get("logged_at", "") > last_seen]

    # Customer chats visible to this agent that have not been opened or got new messages
    chat_seen = load_chat_seen(agent_name)
    visible_chats = load_visible_chats(me["areas"])
    new_chats = sum(1 for c in visible_chats if chat_state(c, chat_seen) != "read")

    visible_followups = load_visible_followups(me["areas"])
    pending_followups = sum(1 for r in visible_followups if r.get("status") == "pending_approval")

    # ---------- Hero with bell ----------
    logo = f'<div class="hero-logo-wrap"><img src="{LOGO_URI}"></div>' if LOGO_URI else ""
    chips = "".join(f'<span class="lang-chip">{esc(a)}</span>' for a in areas)
    badge = f'<span class="bell-badge">{len(unread) if len(unread) < 100 else "99+"}</span>' if unread else ""
    today_hours = fmt_hours(me.get(now.strftime("%a"), "off"))
    st.markdown(
        '<div class="hero-card"><div class="hero-main">'
        f'{logo}<div class="hero-left">'
        '<div class="hero-eyebrow">Agent console</div>'
        f'<div class="hero-title">Welcome, {esc(agent_name)}</div>'
        '<div class="hero-gold-line"></div>'
        f'<div class="hero-chips">{chips}</div>'
        '</div></div>'
        '<div class="hero-right">'
        f'<div class="bell-wrap" title="{len(unread)} new"><span class="bell-icon"></span>{badge}</div>'
        f'<span class="ready-pill"><span class="ready-dot"></span>Today: {esc(today_hours)}</span>'
        '</div></div>',
        unsafe_allow_html=True,
    )

    c1, c2, c3, _ = st.columns([1.4, 1, 1, 4.6])
    with c1:
        if st.button("Mark all as read", type="primary", use_container_width=True, disabled=not unread):
            seen[agent_name] = now.strftime("%Y-%m-%d %H:%M:%S")
            save_seen(seen)
            st.rerun()
    with c2:
        st.button("Refresh", use_container_width=True)
    with c3:
        if st.button("Log out", use_container_width=True):
            _clear_staff_ai_session()
            st.session_state.pop("admin_agent", None)
            st.rerun()

    # ---------- Stat cards ----------
    week_dates = [(today + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
    free_today = sum(
        1 for s in my_slots
        if s.get("date", "").strip() == today.strftime("%Y-%m-%d") and s.get("status", "").strip().lower() == "free"
    )
    free_week = sum(
        1 for s in my_slots
        if s.get("date", "").strip() in week_dates and s.get("status", "").strip().lower() == "free"
    )
    avail_props = sum(1 for p in my_props if p["status"] == "available")

    def stat(label: str, value: Any, sub: str) -> str:
        return (
            f'<div class="stat-card"><div class="stat-label">{esc(label)}</div>'
            f'<div class="stat-value">{esc(str(value))}</div><div class="stat-sub">{esc(sub)}</div></div>'
        )

    st.markdown(
        '<div class="stat-grid">'
        + stat("Upcoming bookings", len(upcoming), "viewings still to come")
        + stat("Free slots today", free_today, "left for today")
        + stat("Free slots this week", free_week, "next 7 days")
        + stat("My properties", f"{avail_props}/{len(my_props)}", "available / total in my areas")
        + stat("New chats", new_chats, "new or with new messages")
        + "</div>",
        unsafe_allow_html=True,
    )

    agent_pending = load_pending_listings_for_areas(me["areas"], status="pending", include_owner=True)

    notif_label = f"Notifications ({len(unread)})" if unread else "Notifications"
    chat_label = f"Conversations ({new_chats} new)" if new_chats else "Conversations"
    fu_label = f"Follow-ups ({pending_followups})"
    pending_label = f"Pending Listings ({len(agent_pending)})"

    if st.session_state.get("agent_listing_notice"):
        st.success(st.session_state.pop("agent_listing_notice"))
    if st.session_state.get("agent_prop_edit_notice"):
        st.success(st.session_state.pop("agent_prop_edit_notice"))

    tab_book, tab_chats, tab_fu, tab_slots, tab_week, tab_props, tab_pending_agent, tab_ai_usage, tab_notif = st.tabs(
        [
            "Upcoming bookings",
            chat_label,
            fu_label,
            "Slots",
            "Weekly schedule",
            f"My properties ({len(my_props)})",
            pending_label,
            "AI Usage",
            notif_label,
        ]
    )

    # ---------- Tab: customer conversations ----------
    with tab_chats:
        render_conversations(agent_name, me["areas"])

    # ---------- Tab: follow-ups ----------
    with tab_fu:
        render_followups(agent_name, me["areas"])

    # ---------- Tab: upcoming bookings ----------
    with tab_book:
        if not upcoming:
            empty_box("No upcoming bookings yet. New bookings will appear here.")
        for dt, s in upcoming:
            pid = str(s.get("property_id", "")).strip()
            prop = prop_by_id.get(pid)
            prop_name = make_property_name(prop) if prop else ""
            days_away = (dt.date() - today).days
            tag = "Today" if days_away == 0 else ("Tomorrow" if days_away == 1 else "")
            tag_html = f'<span class="when-tag">{tag}</span>' if tag else ""
            st.markdown(
                '<div class="booking-card">'
                '<div class="booking-top">'
                f'<span class="booking-name">{esc(s.get("customer_name", ""))}</span>'
                f'<span class="booking-prop">Property {esc(pid)}</span></div>'
                f'<div class="booking-time">{esc(dt.strftime("%a"))} {dt.day} {esc(dt.strftime("%b %Y"))} &middot; '
                f'{esc(fmt_time(dt.strftime("%H:%M")))}{tag_html}</div>'
                f'<div class="booking-meta">{esc(prop_name)}</div>'
                '</div>',
                unsafe_allow_html=True,
            )

    # ---------- Tab: slots (next 7 days) ----------
    with tab_slots:
        st.markdown(
            '<div class="section-note">Your hourly slots for the next 7 days. '
            'Green = free, gold = booked (customer and property shown).</div>',
            unsafe_allow_html=True,
        )
        for i in range(7):
            d = today + timedelta(days=i)
            date_str = d.strftime("%Y-%m-%d")
            sched = me.get(d.strftime("%a"), "off")
            day_slots = sorted(
                [s for s in my_slots if s.get("date", "").strip() == date_str],
                key=lambda s: s.get("time", ""),
            )
            if is_off(sched):
                body = '<span class="slot-chip slot-chip-off">Off</span>'
            elif not day_slots:
                body = '<span class="slot-chip slot-chip-off">No slots left</span>' if i == 0 else \
                       '<span class="slot-chip slot-chip-off">No slots yet</span>'
            else:
                parts = []
                for s in day_slots:
                    label = fmt_time(s.get("time", ""))
                    if s.get("status", "").strip().lower() == "booked":
                        who = esc(s.get("customer_name", ""))
                        pid = esc(str(s.get("property_id", "")))
                        parts.append(f'<span class="slot-chip slot-chip-booked">{esc(label)} &middot; {who} &middot; P{pid}</span>')
                    else:
                        parts.append(f'<span class="slot-chip">{esc(label)}</span>')
                body = "".join(parts)
            st.markdown(
                f'<div class="day-row{" today" if i == 0 else ""}">'
                f'<div class="day-label"><b>{esc(d.strftime("%A"))}</b><span>{d.day} {esc(d.strftime("%b"))}</span></div>'
                f'<div class="day-slots">{body}</div></div>',
                unsafe_allow_html=True,
            )

    # ---------- Tab: weekly schedule ----------
    with tab_week:
        st.markdown(
            '<div class="section-note">Your normal weekly working hours. Each viewing takes one hour, '
            'so the last slot starts one hour before closing.</div>',
            unsafe_allow_html=True,
        )
        cards = []
        for day in DAYS:
            sched = me.get(day, "off")
            off = is_off(sched)
            classes = "week-card" + (" today" if day == now.strftime("%a") else "") + (" off" if off else "")
            sub = "No viewings" if off else f"{hours_count(sched)} slots"
            cards.append(
                f'<div class="{classes}"><div class="week-day">{day}</div>'
                f'<div class="week-hours">{esc(fmt_hours(sched))}</div>'
                f'<div class="week-sub">{sub}</div></div>'
            )
        st.markdown('<div class="week-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)

    # ---------- Tab: properties in my areas ----------
    with tab_props:
        hdr_l, hdr_r = st.columns([3.5, 1.3], vertical_alignment="center")
        with hdr_l:
            st.markdown(
                f'<div class="section-note">Only properties in your areas: {esc(", ".join(areas))}.</div>',
                unsafe_allow_html=True,
            )
        with hdr_r:
            if st.button("Add Property", type="primary", key=f"agent_open_add_{agent_name}", use_container_width=True):
                _clear_edit_prop_dialog()
                _clear_add_prop_dialog()
                st.session_state["add_prop_submit_token"] = secrets.token_hex(8)
                st.session_state["active_add_prop_dialog"] = True
        view = st.radio("Show", ["All", "Available", "Booked"], horizontal=True, label_visibility="collapsed")
        shown = [
            p for p in my_props
            if view == "All" or p["status"] == view.lower()
        ]
        shown.sort(key=lambda p: (str(p["area"]), str(p["property_id"])))
        if not shown:
            empty_box("No properties to show here.")
        else:
            viewing_counts: Dict[str, int] = {}
            for s in all_slots:
                if str(s.get("status", "")).strip().lower() != "booked":
                    continue
                dt = slot_datetime(s)
                if dt and dt > now:
                    k = str(s.get("property_id", "")).strip()
                    viewing_counts[k] = viewing_counts.get(k, 0) + 1

            col_widths = [0.65, 1.85, 0.9, 0.65, 0.85, 1.65, 1.05, 0.85, 0.75, 0.95]
            headers = ["ID", "Area", "Type", "Beds", "Listing", "Price", "Status", "Viewings", "Link", "Edit"]
            with st.container(border=True):
                h_cols = st.columns(col_widths, vertical_alignment="center")
                for h_col, h_label in zip(h_cols, headers):
                    with h_col:
                        st.markdown(f'<div class="pt-prop-th">{h_label}</div>', unsafe_allow_html=True)
                st.markdown('<hr class="pt-prop-hr">', unsafe_allow_html=True)

                for row_idx, p in enumerate(shown):
                    price = p.get("price_pkr")
                    if isinstance(price, int):
                        price_txt = f"PKR {price:,}" + (" / month" if p["listing"] == "rent" else "")
                    else:
                        price_txt = str(price)
                    pill_class = "pill-ok" if p["status"] == "available" else "pill-booked"
                    url = str(p.get("listing_url", "")).strip()
                    link_html = (
                        f'<a class="pt-prop-link" href="{esc(url, quote=True)}" target="_blank" rel="noopener noreferrer">Open</a>'
                        if url.lower().startswith(("http://", "https://"))
                        else '<span class="pt-prop-td">-</span>'
                    )
                    pid = str(p["property_id"]).strip()

                    r_cols = st.columns(col_widths, vertical_alignment="center")
                    with r_cols[0]:
                        st.markdown(f'<div class="pt-prop-td"><b>{esc(pid)}</b></div>', unsafe_allow_html=True)
                    with r_cols[1]:
                        st.markdown(f'<div class="pt-prop-td">{esc(str(p["area"]))}</div>', unsafe_allow_html=True)
                    with r_cols[2]:
                        st.markdown(f'<div class="pt-prop-td">{esc(str(p["type"]).title())}</div>', unsafe_allow_html=True)
                    with r_cols[3]:
                        st.markdown(f'<div class="pt-prop-td">{esc(str(p["bedrooms"]))}</div>', unsafe_allow_html=True)
                    with r_cols[4]:
                        st.markdown(f'<div class="pt-prop-td">{esc(str(p["listing"]).title())}</div>', unsafe_allow_html=True)
                    with r_cols[5]:
                        st.markdown(f'<div class="pt-prop-td">{esc(price_txt)}</div>', unsafe_allow_html=True)
                    with r_cols[6]:
                        st.markdown(f'<span class="pill {pill_class}">{esc(str(p["status"]).title())}</span>', unsafe_allow_html=True)
                    with r_cols[7]:
                        st.markdown(f'<div class="pt-prop-td">{viewing_counts.get(pid, 0)}</div>', unsafe_allow_html=True)
                    with r_cols[8]:
                        st.markdown(link_html, unsafe_allow_html=True)
                    with r_cols[9]:
                        if st.button("Edit", key=f"row_edit_{agent_name}_{pid}", use_container_width=True):
                            _clear_add_prop_dialog()
                            _clear_edit_prop_dialog()
                            st.session_state["active_edit_prop_dialog"] = {
                                "property_id": pid,
                                "agent_name": agent_name,
                            }

                    if row_idx < len(shown) - 1:
                        st.markdown('<hr class="pt-prop-hr">', unsafe_allow_html=True)

    # ---------- Tab: notifications ----------
    with tab_notif:
        if not events:
            empty_box("No notifications yet. New bookings, reschedules and cancellations will show up here.")
        unread_keys = {id(e) for e in unread}
        for e in events[:40]:
            kind = str(e.get("event", "")).strip().lower()
            who = esc(e.get("customer_name", ""))
            pid = esc(e.get("property_id", ""))
            when = esc(e.get("viewing_time", ""))
            if kind == "booked":
                icon, cls, title = "+", "new", "New booking"
                body = f"{who} &middot; Property {pid} &middot; {when}"
            elif kind == "rescheduled":
                icon, cls, title = "&#8635;", "moved", "Viewing rescheduled"
                extra = esc(e.get("details", ""))
                body = f"{who} &middot; Property {pid} &middot; now {when}" + (f" ({extra})" if extra else "")
            elif kind == "cancelled":
                icon, cls, title = "&times;", "gone", "Viewing cancelled"
                body = f"{who} &middot; Property {pid} &middot; {when}"
            else:
                icon, cls, title = "&bull;", "gone", esc(kind.title() or "Update")
                body = f"{who} &middot; Property {pid}"
            st.markdown(
                f'<div class="notif{" unread" if id(e) in unread_keys else ""}">'
                f'<div class="notif-icon {cls}">{icon}</div><div>'
                f'<div class="notif-title">{title}</div><div class="notif-body">{body}</div>'
                f'<div class="notif-time">{esc(e.get("logged_at", ""))}</div></div></div>',
                unsafe_allow_html=True,
            )

    with tab_pending_agent:
        _render_pending_listing_cards(
            agent_pending,
            allowed_areas=me["areas"],
            key_prefix=f"ag_{agent_name}",
            notice_session_key="agent_listing_notice",
            show_no_active_agent_warnings=False,
        )

    with tab_ai_usage:
        _render_agent_ai_usage_tab(agent_name)

    if st.session_state.get("active_edit_prop_dialog"):
        _render_edit_property_dialog(agent_name, my_props)
    elif st.session_state.get("active_add_prop_dialog"):
        _render_add_property_dialog(agent_name, areas)

    _render_staff_ai_widget(role="agent", display_name=agent_name, agent_name=agent_name)


def _render_pending_listing_cards(
    pending_items: List[Dict[str, Any]],
    *,
    allowed_areas: Optional[str],
    key_prefix: str,
    notice_session_key: str,
    show_no_active_agent_warnings: bool = False,
) -> None:
    """Shared Prime Time pending listing review cards for Super Admin and area-scoped agents."""
    if not pending_items:
        empty_box("No pending property listings awaiting review.")
        return

    for item in pending_items:
        lid = str(item.get("listing_id", "")).strip()
        area_txt = str(item.get("area", "")).strip()
        ptype_txt = str(item.get("type", "")).strip().title()
        list_txt = str(item.get("listing", "")).strip().upper()
        try:
            price_fmt = f"PKR {int(str(item.get('price_pkr', '0')).strip()):,}"
        except ValueError:
            price_fmt = f"PKR {item.get('price_pkr', '')}"
        if str(item.get("listing", "")).strip().lower() == "rent":
            price_fmt += " / month"
        size_txt = str(item.get("size_sqft", "")).strip()
        beds_txt = str(item.get("bedrooms", "")).strip()
        baths_txt = str(item.get("bathrooms", "")).strip()
        owner_name_txt = str(item.get("owner_name", "")).strip() or "Unknown"
        owner_phone_txt = str(item.get("owner_phone", "")).strip() or "Unknown"
        created_txt = str(item.get("created_at", "")).strip()
        no_agent_covering = show_no_active_agent_warnings and not agents_for_area(area_txt)
        badge_html = (
            '<span style="background:#FEE2E2;color:#991B1B;border:1px solid #FCA5A5;'
            'font-size:0.74rem;font-weight:700;padding:2px 8px;border-radius:999px;">No active agent</span>'
            if no_agent_covering
            else ""
        )

        with st.container(border=True):
            st.markdown(
                f'<div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:6px;align-items:center;">'
                f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;">'
                f'<span style="font-family:Cormorant Garamond,Georgia,serif;font-size:1.3rem;font-weight:700;color:#0F2A4A;">'
                f'{esc(lid)} &middot; {esc(area_txt)} ({esc(ptype_txt)} &middot; {esc(list_txt)})</span>'
                f'{badge_html}</div>'
                f'<div style="font-weight:700;color:#0F2A4A;">{esc(price_fmt)}</div>'
                f'</div>'
                f'<div style="color:#1B2430;font-size:0.9rem;margin-bottom:6px;">'
                f'Size: <b>{esc(size_txt)} sq ft</b> &middot; '
                f'Bedrooms: <b>{esc(beds_txt)}</b> &middot; '
                f'Bathrooms: <b>{esc(baths_txt)}</b> &middot; '
                f'Submitted: {esc(created_txt)}'
                f'</div>'
                f'<div style="padding:8px 12px;background:#F7F4EE;border:1px solid #E3E7ED;border-radius:8px;'
                f'font-size:0.88rem;margin-bottom:10px;">'
                f'<b>Owner Contact:</b> {esc(owner_name_txt)} &middot; {esc(owner_phone_txt)}'
                f'</div>',
                unsafe_allow_html=True,
            )

            if no_agent_covering:
                st.warning(
                    f"No active agent currently covers {area_txt}. "
                    "If approved now, viewings cannot be booked until an active agent covers this area."
                )

            gallery_imgs = [p for p in get_listing_gallery_photos(lid) if Path(p).is_file()]
            if gallery_imgs:
                for row_start in range(0, len(gallery_imgs), 3):
                    chunk = gallery_imgs[row_start: row_start + 3]
                    p_cols = st.columns(len(chunk))
                    for p_col, p_path in zip(p_cols, chunk):
                        with p_col:
                            st.image(p_path, use_container_width=True)
            else:
                st.caption("No uploaded photos found on disk.")

            a_col, r_col, _ = st.columns([1.3, 1.3, 4])
            with a_col:
                if st.button("Approve", key=f"{key_prefix}_approve_listing_{lid}", type="primary", use_container_width=True):
                    res = approve_listing(lid, allowed_areas=allowed_areas)
                    if res.get("status") == "success":
                        st.session_state[notice_session_key] = res.get("message", f"Approved {lid}.")
                        st.rerun()
                    else:
                        st.error(res.get("message", "Could not approve listing."))
            with r_col:
                if st.button("Reject", key=f"{key_prefix}_reject_listing_{lid}", type="secondary", use_container_width=True):
                    res = reject_listing(lid, allowed_areas=allowed_areas)
                    if res.get("status") == "success":
                        st.session_state[notice_session_key] = res.get("message", f"Rejected {lid}.")
                        st.rerun()
                    else:
                        st.error(res.get("message", "Could not reject listing."))


def _rate_attribution_line(rate_info: Dict[str, Any]) -> str:
    """Format ExchangeRate-API rate note and attribution link safely."""
    rate_val = rate_info.get("rate")
    rate_date = str(rate_info.get("date") or now_karachi().strftime("%Y-%m-%d"))
    mode_tag = "Manual override" if rate_info.get("is_manual") else "Auto daily"
    if rate_val is None:
        rate_str = "rate unavailable"
    else:
        rate_str = f"{float(rate_val):,.2f}".rstrip("0").rstrip(".")
        if "." not in rate_str and float(rate_val) % 1 != 0:
            rate_str = f"{float(rate_val):.2f}"
    return (
        f"PKR approx. at rate {rate_str}, {rate_date} ({mode_tag}) · "
        f"[Rates by ExchangeRate-API]({EXCHANGE_RATE_ATTRIBUTION_URL})"
    )


def _render_agent_ai_usage_tab(agent_name: str) -> None:
    """Render AI Usage & Estimated Cost dashboard scoped strictly to this agent's attributed chats."""
    rate_info = resolve_usd_to_pkr()
    summary = summarize_agent_usage(agent_name, usd_to_pkr=rate_info.get("rate"))
    started_at = summary.get("tracking_started_at")
    started_txt = f"{started_at} (Asia/Karachi)" if started_at else "Tracking not started yet"

    st.markdown(
        '<div class="section-note">'
        '<b>Estimated</b> Gemini AI token and cost usage for chats uniquely attributed to your areas. '
        'Shared, multi-agent, or unassigned chats are excluded to prevent double-counting. '
        f'<br><b>Tracking started:</b> {esc(started_txt)}'
        '</div>',
        unsafe_allow_html=True,
    )
    st.caption(_rate_attribution_line(rate_info))

    def _u_stat(label: str, val: str, sub: str) -> str:
        return (
            f'<div class="stat-card"><div class="stat-label">{esc(label)}</div>'
            f'<div class="stat-value" style="font-size:1.3rem;">{esc(val)}</div>'
            f'<div class="stat-sub">{esc(sub)}</div></div>'
        )

    today_b = summary["today"]
    month_b = summary["this_month"]
    avg_b = summary["avg_per_chat"]

    t_usd, t_pkr = format_cost_display(today_b)
    m_usd, m_pkr = format_cost_display(month_b)
    if avg_b.get("has_unknown_cost") and int(summary["chat_count"]) > 0 and avg_b["usd"] == 0:
        avg_val_txt = "cost unknown"
        avg_sub_txt = f"{avg_b['tokens']:,.0f} avg tokens"
    else:
        avg_val_txt = f"Estimated ${avg_b['usd']:.4f}" if summary["chat_count"] else "$0.00"
        avg_sub_txt = (
            f"{avg_b['tokens']:,.0f} avg tokens · PKR {avg_b['pkr']:,.2f}"
            if summary["chat_count"]
            else "No attributed chats yet"
        )

    st.markdown(
        '<div class="stat-grid">'
        + _u_stat("Today", format_tokens_display(today_b), f"{t_usd} · {t_pkr}")
        + _u_stat("This Month", format_tokens_display(month_b), f"{m_usd} · {m_pkr}")
        + _u_stat("Number of Chats", str(summary["chat_count"]), "uniquely attributed chats")
        + _u_stat("Average per Chat", avg_val_txt, avg_sub_txt)
        + '</div>',
        unsafe_allow_html=True,
    )

    st.markdown("#### Top 5 Most Costly Chats")
    top_chats = summary.get("top_chats") or []
    if not top_chats:
        empty_box("No tracked AI usage for your attributed chats yet.")
    else:
        top_rows = []
        for ch in top_chats:
            c_usd, c_pkr = format_cost_display(ch)
            top_rows.append(
                {
                    "Chat ID": ch.get("chat_id", ""),
                    "Last Activity (PKT)": ch.get("last_timestamp", ""),
                    "Tokens": format_tokens_display(ch),
                    "Estimated Cost (USD)": c_usd,
                    "Estimated Cost (PKR)": c_pkr,
                    "Models": ", ".join(ch.get("models") or []),
                }
            )
        st.dataframe(top_rows, use_container_width=True, hide_index=True)

    # ---------- Separate AI Assistant Usage Section (Agent) ----------
    st.markdown("---")
    st.markdown("#### AI Assistant Usage (Read-Only Assistant)")
    assist_summary = summarize_staff_assistant_usage(agent_name=agent_name, usd_to_pkr=rate_info.get("rate"))
    a_today = assist_summary["agent_today"]
    a_month = assist_summary["agent_this_month"]
    a_total = assist_summary.get("agent_bucket") or {}
    at_usd, at_pkr = format_cost_display(a_today)
    am_usd, am_pkr = format_cost_display(a_month)
    atotal_usd, atotal_pkr = format_cost_display(a_total)
    st.markdown(
        '<div class="stat-grid" style="grid-template-columns: repeat(3, 1fr);">'
        + _u_stat("Assistant Today", format_tokens_display(a_today), f"{a_today['calls']} calls · {at_usd} · {at_pkr}")
        + _u_stat("Assistant This Month", format_tokens_display(a_month), f"{a_month['calls']} calls · {am_usd} · {am_pkr}")
        + _u_stat("Assistant Total", format_tokens_display(a_total), f"{a_total.get('calls', 0)} calls · {atotal_usd} · {atotal_pkr}")
        + '</div>',
        unsafe_allow_html=True,
    )


def _render_super_admin_ai_usage_tab() -> None:
    """Render owner-wide AI Usage dashboard with month filter, USD/PKR totals, and rate override."""
    if st.session_state.get("super_admin_rate_notice"):
        st.success(st.session_state.pop("super_admin_rate_notice"))

    rate_info = resolve_usd_to_pkr()
    all_raw_probe = summarize_combined_usage(month="all", usd_to_pkr=rate_info.get("rate"), allow_fetch=False)
    all_summary = all_raw_probe["chat_summary"]
    started_at = all_raw_probe.get("tracking_started_at")
    started_txt = f"{started_at} (Asia/Karachi)" if started_at else "Tracking not started yet"
    cur_month = now_karachi().strftime("%Y-%m")
    month_choices = ["all"] + sorted({cur_month, *(all_summary.get("available_months") or [])}, reverse=True)

    st.markdown(
        '<div class="section-note">'
        '<b>Estimated</b> Gemini API token and cost summary across customer chats (single-agent + <b>Unassigned / Shared</b>) '
        'and staff <b>AI Assistant</b> usage. No chat or assistant call is counted twice. '
        f'<br><b>Tracking started:</b> {esc(started_txt)}'
        '</div>',
        unsafe_allow_html=True,
    )
    st.caption(_rate_attribution_line(rate_info))

    ctrl_m, ctrl_r, ctrl_save, ctrl_auto = st.columns([1.4, 1.4, 1.1, 1.2], vertical_alignment="bottom")
    with ctrl_m:
        sel_month = st.selectbox(
            "Month (Asia/Karachi)",
            month_choices,
            format_func=lambda m: "All Months" if m == "all" else m,
            key="sa_ai_usage_month",
        )
    with ctrl_r:
        rate_default = str(rate_info.get("rate") or (load_pricing_config().get("usd_to_pkr") or ""))
        manual_input = st.text_input("USD to PKR Rate", value=rate_default, key="sa_manual_fx_input")
    with ctrl_save:
        if st.button("Set Manual Rate", type="primary", key="sa_set_manual_fx", use_container_width=True):
            res = set_manual_exchange_rate(manual_input)
            if res.get("status") == "success":
                st.session_state["super_admin_rate_notice"] = f"Manual USD to PKR rate set to {res['rate']}."
                st.rerun()
            else:
                st.error(res.get("message", "Invalid USD to PKR rate."))
    with ctrl_auto:
        if st.button(
            "Switch back to Auto",
            type="secondary",
            disabled=not bool(rate_info.get("is_manual")),
            key="sa_clear_manual_fx",
            use_container_width=True,
        ):
            res = clear_manual_exchange_rate()
            if res.get("status") == "success":
                st.session_state["super_admin_rate_notice"] = res.get("message", "Switched back to Auto rate.")
                st.rerun()

    combined = summarize_combined_usage(month=sel_month, usd_to_pkr=rate_info.get("rate"), allow_fetch=False)
    sa_summary = combined["chat_summary"]
    assist_summary = combined["assistant_summary"]
    totals = sa_summary["totals"]
    a_totals = combined["assistant_totals"]
    c_totals = combined["combined_totals"]
    tot_usd, tot_pkr = format_cost_display(totals)
    comb_usd, comb_pkr = format_cost_display(c_totals)
    asst_usd, asst_pkr = format_cost_display(a_totals)

    def _sa_u_stat(label: str, val: str, sub: str) -> str:
        return (
            f'<div class="stat-card"><div class="stat-label">{esc(label)}</div>'
            f'<div class="stat-value" style="font-size:1.3rem;">{esc(val)}</div>'
            f'<div class="stat-sub">{esc(sub)}</div></div>'
        )

    st.markdown(
        '<div class="stat-grid">'
        + _sa_u_stat("Combined Tokens (All)", format_tokens_display(c_totals), f"{c_totals['calls']} total API call(s) · no double-counting")
        + _sa_u_stat("Combined Estimated USD", comb_usd, f"Chat {tot_usd} + Assistant {asst_usd}")
        + _sa_u_stat("Combined Estimated PKR", comb_pkr, f"at rate {rate_info.get('rate') or 'N/A'}")
        + _sa_u_stat("Customer Chats", str(totals["chat_count"]), f"{format_tokens_display(totals)} · {tot_usd}")
        + _sa_u_stat("AI Assistant Calls", str(a_totals["calls"]), f"{format_tokens_display(a_totals)} · {asst_usd}")
        + '</div>',
        unsafe_allow_html=True,
    )

    st.markdown("#### Customer Chat Usage")

    table_rows = []
    for row in sa_summary.get("rows") or []:
        r_usd, r_pkr = format_cost_display(row)
        table_rows.append(
            {
                "Agent / Category": row.get("owner", ""),
                "Chats": int(row.get("chat_count", 0)),
                "Calls": int(row.get("calls", 0)),
                "Input Tokens": int(row.get("input_tokens", 0)),
                "Output Tokens (incl. thinking)": int(row.get("output_tokens", 0)),
                "Cached Tokens": int(row.get("cached_tokens", 0)),
                "Total Tokens": format_tokens_display(row),
                "Estimated Cost (USD)": r_usd,
                "Estimated Cost (PKR)": r_pkr,
            }
        )
    table_rows.append(
        {
            "Agent / Category": "Total (Matches Rows)",
            "Chats": int(totals.get("chat_count", 0)),
            "Calls": int(totals.get("calls", 0)),
            "Input Tokens": int(totals.get("input_tokens", 0)),
            "Output Tokens (incl. thinking)": int(totals.get("output_tokens", 0)),
            "Cached Tokens": int(totals.get("cached_tokens", 0)),
            "Total Tokens": format_tokens_display(totals),
            "Estimated Cost (USD)": tot_usd,
            "Estimated Cost (PKR)": tot_pkr,
        }
    )
    st.dataframe(table_rows, use_container_width=True, hide_index=True)

    # ---------- Separate AI Assistant Section (Super Admin) ----------
    st.markdown("#### AI Assistant Usage (Read-Only Staff Assistant)")
    assist_table = []
    for row in assist_summary.get("rows") or []:
        ar_usd, ar_pkr = format_cost_display(row)
        assist_table.append(
            {
                "Staff User": row.get("owner", ""),
                "Calls": int(row.get("calls", 0)),
                "Input Tokens": int(row.get("input_tokens", 0)),
                "Output Tokens (incl. thinking)": int(row.get("output_tokens", 0)),
                "Cached Tokens": int(row.get("cached_tokens", 0)),
                "Total Tokens": format_tokens_display(row),
                "Estimated Cost (USD)": ar_usd,
                "Estimated Cost (PKR)": ar_pkr,
            }
        )
    assist_table.append(
        {
            "Staff User": "AI Assistant Subtotal",
            "Calls": int(a_totals.get("calls", 0)),
            "Input Tokens": int(a_totals.get("input_tokens", 0)),
            "Output Tokens (incl. thinking)": int(a_totals.get("output_tokens", 0)),
            "Cached Tokens": int(a_totals.get("cached_tokens", 0)),
            "Total Tokens": format_tokens_display(a_totals),
            "Estimated Cost (USD)": asst_usd,
            "Estimated Cost (PKR)": asst_pkr,
        }
    )
    st.dataframe(assist_table, use_container_width=True, hide_index=True)


def _clear_staff_ai_session() -> None:
    """Clear floating AI Assistant panel state and session chat history cleanly."""
    for key in (
        "staff_ai_open",
        "staff_ai_owner",
        "staff_ai_messages",
        "staff_ai_gemini_contents",
        "staff_ai_draft_input",
        "staff_ai_busy",
        "staff_ai_pending_prompt",
    ):
        st.session_state.pop(key, None)


def _close_staff_ai_widget() -> None:
    st.session_state["staff_ai_open"] = False


def _open_staff_ai_widget() -> None:
    st.session_state["staff_ai_open"] = True


def _toggle_staff_ai_widget() -> None:
    st.session_state["staff_ai_open"] = not bool(st.session_state.get("staff_ai_open"))


def _clear_staff_ai_chat() -> None:
    if bool(st.session_state.get("staff_ai_busy")):
        return
    st.session_state["staff_ai_messages"] = []
    st.session_state["staff_ai_gemini_contents"] = []
    st.session_state.pop("staff_ai_busy", None)
    st.session_state.pop("staff_ai_pending_prompt", None)


def _staff_ai_suggested_questions(role: str) -> List[str]:
    """Return 3 strictly role-scoped quick question suggestions for the empty widget state."""
    if role == "super_admin":
        return [
            "Show agency business counts",
            "List pending owner listings",
            "Show AI usage summary this month",
        ]
    return [
        "Show my upcoming bookings",
        "What free slots do I have tomorrow?",
        "List available properties in my areas",
    ]


def _queue_staff_ai_question(question_text: str) -> None:
    """Append user prompt and trigger an immediate busy rerun showing Typing... with locked controls."""
    if bool(st.session_state.get("staff_ai_busy")):
        return
    q_clean = str(question_text or "").strip()
    if not q_clean:
        return
    msgs = list(st.session_state.get("staff_ai_messages") or [])
    msgs.append({"role": "user", "content": q_clean})
    st.session_state["staff_ai_messages"] = msgs
    st.session_state["staff_ai_pending_prompt"] = q_clean
    st.session_state["staff_ai_busy"] = True
    st.rerun()


def _render_staff_ai_widget(role: str, display_name: str, agent_name: str = "") -> None:
    """
    Render floating bottom-right Read-Only Prime Time AI Assistant widget using
    Streamlit st.container(key=...) -> .st-key-... fixed positioning.
    Placed outside @st.fragment(run_every=CHAT_REFRESH_SECONDS) so 5s Conversations
    auto-refresh never closes the panel or clears typed input. Never rendered on login.
    """
    owner_sig = f"{role}:{agent_name or 'Super Admin'}"
    if st.session_state.get("staff_ai_owner") != owner_sig:
        st.session_state["staff_ai_owner"] = owner_sig
        st.session_state["staff_ai_messages"] = []
        st.session_state["staff_ai_gemini_contents"] = []
        st.session_state["staff_ai_open"] = False
        st.session_state["staff_ai_busy"] = False
        st.session_state["staff_ai_pending_prompt"] = ""

    is_open = bool(st.session_state.get("staff_ai_open"))
    if not is_open and LOGO_URI:
        st.markdown(
            f"<style>"
            f".st-key-staff_ai_fab button > div {{ display: none !important; }}"
            f".st-key-staff_ai_fab button::before {{"
            f'content: ""; position: absolute !important; inset: 0 !important; '
            f'width: 100% !important; height: 100% !important; border-radius: 50% !important; '
            f'background: #FFFFFF url("{LOGO_URI}") center / 70% 70% no-repeat !important;'
            f"}}"
            f"</style>",
            unsafe_allow_html=True,
        )

    if is_open:
        pending_prompt = str(st.session_state.get("staff_ai_pending_prompt") or "").strip()
        is_busy = bool(st.session_state.get("staff_ai_busy")) and bool(pending_prompt)
        quota = staff_assistant.get_staff_daily_usage(role, agent_name or "Super Admin")

        with st.container(key="staff_ai_panel", border=True):
            with st.container(key="staff_ai_header", border=False):
                h_left, h_clear, h_close = st.columns([6.6, 1.1, 1.1], vertical_alignment="center")
                with h_left:
                    logo_tag = f'<img class="pt-staff-head-logo" src="{LOGO_URI}" alt="Prime Time">' if LOGO_URI else ""
                    st.markdown(
                        f'<div style="display:flex;align-items:center;gap:9px;min-width:0;">{logo_tag}'
                        f'<div style="min-width:0;"><div class="pt-staff-head-title">Prime Time AI Assistant</div>'
                        f'<div class="pt-staff-head-sub">Read-only &middot; '
                        f'{quota["remaining"]}/{quota["limit"]} left</div></div></div>',
                        unsafe_allow_html=True,
                    )
                with h_clear:
                    st.button(
                        "↺",
                        key="staff_ai_clear_btn",
                        on_click=_clear_staff_ai_chat,
                        disabled=is_busy,
                        help="Clear chat",
                        use_container_width=True,
                    )
                with h_close:
                    st.button("×", key="staff_ai_close_btn", on_click=_close_staff_ai_widget, help="Close", use_container_width=True)

            msgs = list(st.session_state.get("staff_ai_messages") or [])
            with st.container(key="staff_ai_msgs", border=False):
                if not msgs:
                    greet_badge = (
                        f'<img class="pt-staff-greet-badge" src="{LOGO_URI}" alt="PT">'
                        if LOGO_URI
                        else '<span class="pt-staff-greet-badge-txt">PT</span>'
                    )
                    st.markdown(
                        '<div class="pt-staff-msg-ai">'
                        f'<div class="pt-staff-greet-head">{greet_badge}<span>Prime Time AI Assistant</span></div>'
                        f'<div>Hi {esc(display_name)}! I&#x27;m Prime Time AI Assistant. Ask a read-only question below.</div>'
                        '</div>',
                        unsafe_allow_html=True,
                    )
                    with st.container(key="staff_ai_chips", border=False):
                        for idx, chip_q in enumerate(_staff_ai_suggested_questions(role)):
                            if st.button(
                                chip_q,
                                key=f"staff_ai_chip_{role}_{idx}",
                                type="secondary",
                                disabled=is_busy,
                                use_container_width=False,
                            ):
                                _queue_staff_ai_question(chip_q)
                if msgs or is_busy:
                    bubbles_html: List[str] = []
                    for m in msgs:
                        css_cls = "pt-staff-msg-user" if m.get("role") == "user" else "pt-staff-msg-ai"
                        bubbles_html.append(f'<div class="{css_cls}">{rich_text(m.get("content", ""))}</div>')
                    if is_busy:
                        bubbles_html.append('<div class="pt-staff-msg-ai pt-staff-typing">Typing...</div>')
                    st.markdown(f'<div class="pt-staff-thread">{"".join(bubbles_html)}</div>', unsafe_allow_html=True)

            with st.container(key="staff_ai_input_bar", border=False):
                with st.form("staff_ai_form", clear_on_submit=True):
                    c_in, c_send = st.columns([4.4, 1.0], vertical_alignment="center")
                    with c_in:
                        user_q = st.text_input(
                            "Message...",
                            key="staff_ai_draft_input",
                            label_visibility="collapsed",
                            placeholder="Message...",
                            disabled=is_busy,
                        )
                    with c_send:
                        sent_go = st.form_submit_button("➤", type="primary", disabled=is_busy, use_container_width=True)

            if not is_busy and sent_go and user_q.strip():
                _queue_staff_ai_question(user_q)

        if is_busy and pending_prompt:
            try:
                res = staff_assistant.run_staff_assistant_turn(
                    pending_prompt,
                    role=role,
                    agent_name=agent_name,
                    history_contents=st.session_state.get("staff_ai_gemini_contents") or [],
                )
                reply_text = str(res.get("reply") or "").strip() or "AI Assistant is temporarily unavailable. Please try again in a moment."
                updated_msgs = list(st.session_state.get("staff_ai_messages") or [])
                updated_msgs.append({"role": "assistant", "content": reply_text})
                st.session_state["staff_ai_messages"] = updated_msgs
                if res.get("history_contents") is not None:
                    st.session_state["staff_ai_gemini_contents"] = res.get("history_contents") or []
            except Exception:
                updated_msgs = list(st.session_state.get("staff_ai_messages") or [])
                updated_msgs.append(
                    {"role": "assistant", "content": "AI Assistant is temporarily unavailable. Please try again in a moment."}
                )
                st.session_state["staff_ai_messages"] = updated_msgs
            finally:
                st.session_state["staff_ai_busy"] = False
                st.session_state["staff_ai_pending_prompt"] = ""
            st.rerun()

    with st.container(key="staff_ai_fab", border=False):
        st.button(
            "⌄" if is_open else "",
            key="staff_ai_fab_btn",
            on_click=_toggle_staff_ai_widget,
            help="Minimize Prime Time AI Assistant" if is_open else "Prime Time AI Assistant",
        )


# ==============================================================================
# Super Admin Panel (Owner only)
# ==============================================================================

def render_super_admin_panel(agents: List[Dict[str, Any]]) -> None:
    now = datetime.now()
    today_str = now.date().strftime("%Y-%m-%d")

    try:
        ensure_slots(14)
    except Exception:
        pass

    all_slots = load_slots()
    props_all = load_properties()
    active_names_lower = {a["agent_name"].strip().lower() for a in agents if is_agent_active(a)}

    upcoming_count = sum(
        1 for s in all_slots
        if str(s.get("status", "")).strip().lower() == "booked"
        and (dt := slot_datetime(s)) is not None
        and dt > now
    )

    free_today_all = sum(
        1 for s in all_slots
        if s.get("date", "").strip() == today_str
        and str(s.get("status", "")).strip().lower() == "free"
        and s.get("agent_name", "").strip().lower() in active_names_lower
    )
    avail_props = sum(1 for p in props_all if str(p.get("status", "")).strip().lower() == "available")
    active_count = sum(1 for a in agents if is_agent_active(a))

    # Hero card matching admin.py Navy/Gold/Ivory theme
    logo = f'<div class="hero-logo-wrap"><img src="{LOGO_URI}"></div>' if LOGO_URI else ""
    st.markdown(
        '<div class="hero-card"><div class="hero-main">'
        f'{logo}<div class="hero-left">'
        '<div class="hero-eyebrow">Prime Time Properties &middot; Owner Console</div>'
        '<div class="hero-title">Super Admin Panel</div>'
        '<div class="hero-gold-line"></div>'
        '<div class="hero-chips"><span class="lang-chip">Owner Access</span>'
        '<span class="lang-chip">Agency Overview</span></div>'
        '</div></div>'
        '<div class="hero-right">'
        f'<span class="ready-pill"><span class="ready-dot"></span>{active_count} Active Agents</span>'
        '</div></div>',
        unsafe_allow_html=True,
    )

    c1, c2, _ = st.columns([1.2, 1.2, 6])
    with c1:
        if st.button("Refresh", use_container_width=True):
            st.rerun()
    with c2:
        if st.button("Log out", use_container_width=True):
            _clear_staff_ai_session()
            st.session_state.pop("admin_agent", None)
            st.rerun()

    # ---------- Top 4 KPI Stat Cards ----------
    def _sa_stat(label: str, value: Any, sub: str) -> str:
        return (
            f'<div class="stat-card"><div class="stat-label">{esc(label)}</div>'
            f'<div class="stat-value">{esc(str(value))}</div><div class="stat-sub">{esc(sub)}</div></div>'
        )

    st.markdown(
        '<div class="stat-grid">'
        + _sa_stat("Total Agents", f"{active_count}/{len(agents)}", "active / total agents")
        + _sa_stat("Upcoming Bookings", upcoming_count, "agency-wide viewings")
        + _sa_stat("Available Properties", f"{avail_props}/{len(props_all)}", "ready for viewings")
        + _sa_stat("Free Slots Today", free_today_all, "across active agents")
        + '</div>',
        unsafe_allow_html=True,
    )

    if st.session_state.get("super_admin_notice"):
        st.success(st.session_state.pop("super_admin_notice"))
    if st.session_state.get("super_admin_reassigned"):
        reassigned = st.session_state.pop("super_admin_reassigned")
        lines = [
            f"- {r['customer_name']}, Property {r['property_id']}, {r['viewing_time']}: "
            f"{r['old_agent']} -> {r['new_agent']}. Please inform the customer."
            for r in reassigned
        ]
        st.warning("Reassigned upcoming bookings (please inform customers):\n" + "\n".join(lines))
    if st.session_state.get("super_admin_pending_orphan_notice"):
        orphan_info = st.session_state.pop("super_admin_pending_orphan_notice")
        ag = orphan_info.get("agent", "")
        orphan_items = orphan_info.get("items") or []
        orphan_lines = [f"- {it['listing_id']} ({it['area']})" for it in orphan_items]
        st.warning(
            f"{ag} ki {len(orphan_items)} pending listings hain. "
            "Aap Pending Listings tab se approve ya reject kar sakte hain.\n"
            + "\n".join(orphan_lines)
        )
    if st.session_state.get("super_admin_secret_snippet"):
        snippet = st.session_state.pop("super_admin_secret_snippet")
        st.info("Add this to `.env` / Streamlit Secrets so the new agent's password persists across redeploys:")
        st.code(snippet, language="toml")

    pending_listings = load_pending_listings(status="pending", include_owner=True)

    tab_overview, tab_add, tab_edit, tab_status, tab_pending, tab_sa_ai_usage = st.tabs(
        [
            "All Agents Overview",
            "Add New Agent",
            "Edit Agent Details",
            "Activate / Deactivate",
            f"Pending Listings ({len(pending_listings)})",
            "AI Usage",
        ]
    )

    with tab_overview:
        overview_rows = []
        for a in agents:
            row = {
                "Agent Name": a.get("agent_name", "").strip(),
                "Status": "Active" if is_agent_active(a) else "Inactive",
                "Areas": a.get("areas", "").strip(),
            }
            for d in DAYS:
                row[d] = a.get(d, "off").strip() or "off"
            overview_rows.append(row)
        st.dataframe(overview_rows, use_container_width=True, hide_index=True)

    with tab_add:
        with st.form("add_agent_form"):
            new_name = st.text_input("Agent Name", placeholder="e.g. Bilal")
            new_areas = st.text_input("Areas (semicolon-separated)", placeholder="e.g. Clifton;DHA Phase 6")
            cols = st.columns(7)
            new_sched = {}
            for idx, d in enumerate(DAYS):
                default_val = "off" if d == "Sun" else "10:00-19:00"
                new_sched[d] = cols[idx].text_input(d, value=default_val, key=f"add_sched_{d}")
            new_pass = st.text_input("Initial Password", type="password")
            add_go = st.form_submit_button("Add Agent", type="primary")

        if add_go:
            if not new_pass.strip():
                st.error("Initial Password is required for a new agent.")
            else:
                res = add_agent(new_name, new_areas, new_sched, active=True)
                if res["status"] != "success":
                    st.error(res["message"])
                else:
                    _save_agent_password(new_name, new_pass.strip())
                    st.session_state["super_admin_notice"] = f"Agent '{new_name.strip()}' added successfully."
                    st.session_state["super_admin_secret_snippet"] = f'{env_key(new_name)} = "{new_pass.strip()}"'
                    st.rerun()

    with tab_edit:
        if not agents:
            empty_box("No agents found in agents.csv.")
        else:
            agent_names = [a["agent_name"].strip() for a in agents]
            sel_edit = st.selectbox("Select Agent to Edit", agent_names, key="edit_agent_select")
            cur_row = next(a for a in agents if a["agent_name"].strip() == sel_edit)
            with st.form(f"edit_agent_form_{sel_edit}"):
                edit_areas = st.text_input("Areas (semicolon-separated)", value=cur_row.get("areas", ""))
                cols = st.columns(7)
                edit_sched = {}
                for idx, d in enumerate(DAYS):
                    edit_sched[d] = cols[idx].text_input(
                        d,
                        value=cur_row.get(d, "off") or "off",
                        key=f"edit_{sel_edit}_{d}",
                    )
                edit_go = st.form_submit_button("Save Changes", type="primary")

            if edit_go:
                res = update_agent(sel_edit, edit_areas, edit_sched)
                if res["status"] != "success":
                    st.error(res["message"])
                else:
                    st.session_state["super_admin_notice"] = f"Updated details for '{sel_edit}'."
                    st.rerun()

    with tab_status:
        if not agents:
            empty_box("No agents found in agents.csv.")
        else:
            agent_names = [a["agent_name"].strip() for a in agents]
            sel_status = st.selectbox("Select Agent", agent_names, key="status_agent_select")
            sel_row = next(a for a in agents if a["agent_name"].strip() == sel_status)
            currently_active = is_agent_active(sel_row)
            st.write(f"Current status: **{'Active' if currently_active else 'Inactive'}**")

            if currently_active:
                if st.button(f"Deactivate {sel_status}", type="primary"):
                    res = deactivate_agent_safely(sel_status)
                    if res["status"] == "blocked":
                        st.error(res["message"])
                        for u in res.get("unassigned", []):
                            st.write(
                                f"- {u['customer_name']} | Property {u['property_id']} | {u['viewing_time']}"
                            )
                    elif res["status"] == "success":
                        st.session_state["super_admin_notice"] = f"Agent '{sel_status}' deactivated."
                        if res.get("reassigned"):
                            st.session_state["super_admin_reassigned"] = res["reassigned"]
                        orphans = find_orphaned_pending_listings(sel_row.get("areas", ""))
                        if orphans:
                            st.session_state["super_admin_pending_orphan_notice"] = {
                                "agent": sel_status,
                                "items": [
                                    {"listing_id": str(o.get("listing_id", "")), "area": str(o.get("area", ""))}
                                    for o in orphans
                                ],
                            }
                        st.rerun()
                    else:
                        st.error(res.get("message", "Could not deactivate agent."))
            else:
                if st.button(f"Reactivate {sel_status}", type="primary"):
                    res = activate_agent(sel_status)
                    if res["status"] == "success":
                        st.session_state["super_admin_notice"] = f"Agent '{sel_status}' reactivated."
                        st.rerun()
                    else:
                        st.error(res.get("message", "Could not reactivate agent."))

    with tab_pending:
        _render_pending_listing_cards(
            pending_listings,
            allowed_areas=None,
            key_prefix="sa",
            notice_session_key="super_admin_notice",
            show_no_active_agent_warnings=True,
        )

    with tab_sa_ai_usage:
        _render_super_admin_ai_usage_tab()

    _render_staff_ai_widget(role="super_admin", display_name=OWNER_ACCOUNT, agent_name="")


# ==============================================================================
# Entry
# ==============================================================================

try:
    AGENTS = load_agents()
except Exception as exc:
    st.error(f"Could not read agents.csv: {exc}")
    st.stop()

current_user = st.session_state.get("admin_agent")
if current_user == OWNER_ACCOUNT:
    render_super_admin_panel(AGENTS)
elif current_user:
    cur_row = next((a for a in AGENTS if a["agent_name"].strip() == current_user), None)
    if cur_row is None or not is_agent_active(cur_row):
        st.session_state.pop("admin_agent", None)
        render_login(AGENTS)
    else:
        render_dashboard(current_user, AGENTS)
else:
    render_login(AGENTS)