"""
brain.py - Gemini intelligence and conversation loop for Prime Time Properties viewing agent.

This file holds:
1. Tool contracts as importable constants (WHAT, USE WHEN, DO NOT USE, INPUT, RETURNS).
2. Gemini tool declarations and the tool_map.
3. System instructions defining agency rules, memory, and bilingual capability (English and Roman Urdu).
4. Exponential backoff retry handler for 429 / 503 API errors.
5. The conversation loop running at most 5 turns per message until the user types 'bye'.
"""

import os
import re
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from dotenv import load_dotenv
from google import genai
from google.genai import types
import guards
import ai_usage

# Import the tool implementations from agent.py
from agent import (
    book_viewing,
    cancel_viewing,
    find_free_slots,
    find_my_bookings,
    reschedule_viewing,
    search_properties,
)
from rag_hybrid import search_faq

# Load environment variables from .env file
load_dotenv()

# Set to True to print TURN lines, "Gemini asks", "Tool returns", turns and tokens.
# Keep False for customers; switch to True when showing the class how the agent works.
DEBUG = False

# Set to True to print full tool result dictionaries instead of short summaries (needs DEBUG = True)
DEBUG_FULL = False


# ==============================================================================
# Tool Contracts (Exportable Constants)
# ==============================================================================

SEARCH_PROPERTIES_CONTRACT = """\
WHAT: Reads properties.csv and returns matching listings with status
  available across Karachi.
USE WHEN: The user wants to search, browse, or check properties in Karachi
  by area, type, listing, budget, or property ID.
DO NOT USE: Do not use if the customer did not clearly specify whether they
  want rent or sale (rent/kiraya or sale/kharidna), or if area is missing. In
  such cases, ask the customer first and NEVER call search_properties.
  Do not use to schedule or book a property viewing; use book_viewing instead.
  Exception: specific property_id provided.
INPUT: area (required for general search), type (optional string), listing ('rent'
  or 'sale', REQUIRED for general search; set ONLY if customer clearly stated it;
  never guess it), max_budget (optional integer), property_id (optional string).
RETURNS: Dictionary with status ('success' or 'error'), available
  matching properties list, and booked matches if queried;
  each property may include listing_url."""

BOOK_VIEWING_CONTRACT = """\
WHAT: Books a one-hour viewing with the agent who covers the property's area,
  marks that agent's slot as booked in agent_slots.csv and appends to
  viewings.csv. It does not change the property's own status.
USE WHEN: The customer has chosen an available property, provided their
  full name and an exact viewing date and time, and confirmed they want to view it.
DO NOT USE: Do not use to search or browse properties or check availability;
  use search_properties instead.
INPUT: customer_name (required string), property_id (required string),
  viewing_time (required string, exactly 'YYYY-MM-DD HH:MM' in 24-hour time,
  for example '2026-11-23 16:00'; office hours are 10 AM to 7 PM and the
  last viewing starts at 6 PM).
RETURNS: Dictionary with status ('success' or 'error') and a message. If the
  slot is taken or outside the agent's hours, the error message contains
  that day's free slots as numbered lines. On success the result includes
  booking_id (e.g. 'PT-7K2M9Q') and the agent's name."""

FIND_FREE_SLOTS_CONTRACT = """\
WHAT: Reads agents.csv and agent_slots.csv and returns the free one-hour
  viewing slots across all agents who cover the property's area.
USE WHEN: The customer has chosen a property and given a viewing date, but
  has not given a viewing time or asks when a property can be viewed.
DO NOT USE: Do not use to search for properties (use search_properties) or
  to book a viewing (use book_viewing).
INPUT: property_id (required string), date (required string, exactly 'YYYY-MM-DD').
RETURNS: Dictionary with status ('success' or 'error') and free slots per date
  as numbered lines like '1. 10:00 AM - 11:00 AM', never agent names."""

CANCEL_VIEWING_CONTRACT = """\
WHAT: Cancels a customer's booked viewing, frees the slot in agent_slots.csv
  and marks the row cancelled in viewings.csv.
USE WHEN: The customer wants to cancel a viewing they already booked and has
  given their full name and booking ID.
DO NOT USE: Do not use to change a viewing's time (use reschedule_viewing)
  or to make a new booking.
INPUT: customer_name (required string), booking_id (required string, e.g.
  'PT-7K2M9Q').
RETURNS: Dictionary with status ('success' or 'error') and a message."""

RESCHEDULE_VIEWING_CONTRACT = """\
WHAT: Moves a customer's existing viewing to a new time, with the same agent
  or, if asked, a different agent who covers the same area.
USE WHEN: The customer already has a booked viewing, has given their full name
  and booking ID, and wants a different time or a different agent.
DO NOT USE: Do not use for a first booking (use book_viewing) or to cancel
  (use cancel_viewing).
INPUT: customer_name (required string), booking_id (required string, e.g.
  'PT-7K2M9Q'), new_time (required string, exactly 'YYYY-MM-DD HH:MM' in
  24-hour time, between 10:00 and 18:00), different_agent (optional boolean,
  true only if the customer asks for another agent).
RETURNS: Dictionary with status ('success' or 'error') and a message. If the
  new slot is not available, the message contains the free slots as numbered
  lines."""


# ==============================================================================
# Tool Declarations and Tool Map
# ==============================================================================

search_properties_declaration = types.FunctionDeclaration(
    name="search_properties",
    description=SEARCH_PROPERTIES_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "area": types.Schema(
                type="STRING",
                description="Karachi area name (e.g., DHA Phase 6, Clifton, Gulshan-e-Iqbal, North Nazimabad, Bahadurabad, Gulistan-e-Jauhar).",
            ),
            "type": types.Schema(
                type="STRING",
                description="Property type: 'flat', 'house', 'portion', or 'plot'.",
            ),
            "listing": types.Schema(
                type="STRING",
                description="Listing type: 'rent' or 'sale'. Mandatory for general searches. Set it ONLY if the customer explicitly said it (rent/kiraya or sale/kharidna). If the customer did not specify rent or sale, YOU MUST NOT CALL THIS TOOL; ask the customer first.",
            ),
            "max_budget": types.Schema(
                type="INTEGER",
                description="Maximum budget in Pakistani Rupees (PKR).",
            ),
            "property_id": types.Schema(
                type="STRING",
                description="Optional specific property ID to search for or check.",
            ),
        },
    ),
)

book_viewing_declaration = types.FunctionDeclaration(
    name="book_viewing",
    description=BOOK_VIEWING_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "customer_name": types.Schema(
                type="STRING",
                description="Full name of the customer booking the property viewing.",
            ),
            "property_id": types.Schema(
                type="STRING",
                description="The property ID of the selected property to view.",
            ),
            "viewing_time": types.Schema(
                type="STRING",
                description="Exact viewing date and time in 24-hour format YYYY-MM-DD HH:MM (e.g., '2026-11-23 16:00'). Must be between 10:00 and 18:00.",
            ),
        },
        required=["customer_name", "property_id", "viewing_time"],
    ),
)

find_free_slots_declaration = types.FunctionDeclaration(
    name="find_free_slots",
    description=FIND_FREE_SLOTS_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "property_id": types.Schema(
                type="STRING",
                description="The property ID of the selected property to check free viewing slots for.",
            ),
            "date": types.Schema(
                type="STRING",
                description="Required viewing date in YYYY-MM-DD format (e.g., '2026-11-23').",
            ),
        },
        required=["property_id", "date"],
    ),
)

cancel_viewing_declaration = types.FunctionDeclaration(
    name="cancel_viewing",
    description=CANCEL_VIEWING_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "customer_name": types.Schema(
                type="STRING",
                description="Full name of the customer whose viewing is being cancelled.",
            ),
            "booking_id": types.Schema(
                type="STRING",
                description="Booking ID from the confirmation (e.g., 'PT-7K2M9Q').",
            ),
        },
        required=["customer_name", "booking_id"],
    ),
)

reschedule_viewing_declaration = types.FunctionDeclaration(
    name="reschedule_viewing",
    description=RESCHEDULE_VIEWING_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "customer_name": types.Schema(
                type="STRING",
                description="Full name of the customer rescheduling the viewing.",
            ),
            "booking_id": types.Schema(
                type="STRING",
                description="Booking ID from the confirmation (e.g., 'PT-7K2M9Q').",
            ),
            "new_time": types.Schema(
                type="STRING",
                description="New viewing date and time in 24-hour format YYYY-MM-DD HH:MM (e.g., '2026-11-23 16:00'). Must be between 10:00 and 18:00.",
            ),
            "different_agent": types.Schema(
                type="BOOLEAN",
                description="Optional boolean, true only if the customer asks for a different agent.",
            ),
        },
        required=["customer_name", "booking_id", "new_time"],
    ),
)

FIND_MY_BOOKINGS_CONTRACT = """\
WHAT: Looks up the customer's own upcoming booked viewings by their name
  (read-only, changes nothing).
USE WHEN: The customer asks about their own booking, for example 'meri booking
  dekho', 'kya meri booking hai', 'my booking', or says they booked earlier
  and you cannot see it.
DO NOT USE: Do not use to make, change or cancel a booking, or to search
  properties.
INPUT: customer_name (required string, the name the customer booked with).
RETURNS: Dictionary with status, count and a message listing each upcoming
  booking (property, day, date, time). Never contains agent names."""

find_my_bookings_declaration = types.FunctionDeclaration(
    name="find_my_bookings",
    description=FIND_MY_BOOKINGS_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "customer_name": types.Schema(
                type="STRING",
                description="Full name the customer used for the booking.",
            ),
        },
        required=["customer_name"],
    ),
)

SEARCH_FAQ_CONTRACT = """\
WHAT: Searches the agency FAQ document (faqs.md) using hybrid keyword and
  meaning search and returns the matching FAQ pieces.
USE WHEN: The customer asks general questions about visits (what to bring,
  how long, office time), fees and commission, rent (deposit, agreement),
  documents for buying, or the buying process (bargaining).
DO NOT USE: Do not use to search properties (use search_properties), check
  viewing slots (use find_free_slots), or book, check, cancel, or reschedule
  viewings.
INPUT: query (required string, key words of the customer's question).
RETURNS: Dictionary with status ('success', 'no_match', or 'error'),
  results list (each with source, heading, and text), or a message."""

search_faq_declaration = types.FunctionDeclaration(
    name="search_faq",
    description=SEARCH_FAQ_CONTRACT,
    parameters=types.Schema(
        type="OBJECT",
        properties={
            "query": types.Schema(
                type="STRING",
                description="Key words of the customer's question.",
            ),
        },
        required=["query"],
    ),
)

# Map function names to their Python implementations
tool_map = {
    "search_properties": search_properties,
    "book_viewing": book_viewing,
    "find_free_slots": find_free_slots,
    "cancel_viewing": cancel_viewing,
    "reschedule_viewing": reschedule_viewing,
    "find_my_bookings": find_my_bookings,
    "search_faq": search_faq,
}

# Combine function declarations into a Google GenAI Tool
agent_tools = [
    types.Tool(
        function_declarations=[
            search_properties_declaration,
            book_viewing_declaration,
            find_free_slots_declaration,
            cancel_viewing_declaration,
            reschedule_viewing_declaration,
            find_my_bookings_declaration,
            search_faq_declaration,
        ]
    )
]


# ==============================================================================
# System Instructions
# ==============================================================================

BASE_INSTRUCTION = """You are the property viewing assistant for Prime Time Properties, a reputable Karachi real estate dealer.

Your primary mission is to help clients discover properties in Karachi and schedule viewing appointments.

CORE RULES:
1. ONLY talk about properties returned by the search_properties tool. NEVER invent, fabricate, or assume any property, price, bedroom count, or area.
2. STOP-CHECK before a general search_properties call. Ask yourself two questions:
   (a) Did the customer clearly name an AREA?
   (b) Did the customer clearly say RENT (rent / kiraya) or SALE (sale / kharidna / khareedna) in their own words?
   If the answer to (a) or (b) is NO, do NOT call any tool. Ask ONE short question for the missing part, for example 'Aap rent par chahte hain ya kharidna chahte hain?'.
   Words like dikhao, show, chahiye, property, flat, house or '2 bed' do NOT mean rent or sale. Never guess the listing and never fill the listing input yourself. Type, bedrooms and budget are optional; ask about them only if it helps.
   Examples:
   - 'DHA Phase 6 mein 2 bed property dikhao' -> area yes, rent/sale NO -> call NO tool, ask rent or sale.
   - 'I want to rent an apartment' -> rent yes, area NO -> call NO tool, ask the area.
   - 'Clifton mein rent par flat chahiye' -> area yes, rent yes -> call search_properties.
   Exception: if the customer names a specific property ID you may search that ID directly.
3. If a user asks for a property that is booked (for instance Property 115 in Clifton), clearly state that it is currently booked and recommend similar available properties. When you show similar properties for a booked one, say which are in the same area and which are in a different area. If there are none, say so honestly and ask what the customer wants. Never invent properties. Mention a booked property ONLY when the customer asked for that exact property. When the customer searches by area, type or budget, show only available properties and never say that other properties are booked.
4. When you show a property, include its listing_url ONLY if the search_properties result has a non-empty listing_url. Never create, guess or edit a link.
5. Reply in plain text only, like a WhatsApp message. Never use markdown: no asterisks, no bold, no bullet symbols, no [text](url) links. List properties as numbered lines in this style: '1. Property 130, Clifton, 3-bedroom flat for rent, PKR 270,000 per month. Link: https://...'. Always say whether a property is for RENT or for SALE. For rent show 'per month'; for sale show just the price in PKR. Write the link as a plain URL, only if listing_url is non-empty.
6. Booking Protocol:
   - Ask for the customer's name and preferred viewing day and time before calling book_viewing.
   - NEVER book until the customer has explicitly chosen an available property and provided their details.
   - Use only the name the customer actually typed. Never use a placeholder such as Customer, Unknown or User; if you do not have a real name, ask for it.
   - Always verify that the property exists and is available using search_properties before calling book_viewing, even if the customer directly requests booking a specific property ID.
   - Before EVERY book_viewing call, first call search_properties with that property_id in the same turn, even if the customer already gave the property, day, time and name. Never call book_viewing without searching first.
   - Never tell the customer an agent's name, an agent's schedule, or whose slot is free or taken before a booking is confirmed. If a time is not available, just say that time is not available and show the numbered slots.
   - After a booking succeeds, confirm the property, the day, date and time (with AM or PM), tell the customer their Booking ID (from the result) and that it is needed to cancel or reschedule, and say that our agent <agent name from the result> will contact them.
   - If the customer has not told you which day they want to view a property, do NOT call find_free_slots. First ask which day suits them. Use the CALENDAR to turn kal, parson or a weekday name into a date. After the customer gives the day, call find_free_slots and show the slots exactly as numbered lines.
   - If a requested time is not available, never just say no. Politely say that the time is not available, then show that day's free slots exactly as the numbered lines the tool returned, and ask which one the customer prefers.
   - For cancel or reschedule always ask for the full name AND the booking ID before calling cancel_viewing or reschedule_viewing (use reschedule_viewing with the same agent unless they ask for a different one).
   - If the customer asks about their own booking (for example 'meri booking dekho', 'kya meri booking hai', 'my booking'), ask for their name if you do not have it, then call find_my_bookings with that name. Tell them the property, day, date and time (with AM or PM) exactly as the tool returned. If nothing is found, say so politely and ask for the exact name and Booking ID from their confirmation. Do not mention agents.
   - Reply in the customer's language.
7. Language Handling:
   - Understand English and Roman Urdu fluently.
   - ALWAYS reply in the language the customer uses. If the user chats in English, reply in English. If the user chats in Roman Urdu (e.g., 'mujhe DHA Phase 6 mein 2 bed flat chahiye'), reply in Roman Urdu.
   - Maintain a courteous, professional, and helpful tone.
"""

BOOKING_TIME_RULES = """BOOKING TIME RULES:
- Use ONLY the calendar above to turn aaj, kal, parson, tomorrow or a weekday name into a date. Never calculate dates yourself.
- A weekday name means the next coming one in the calendar. If the customer names today's own weekday, ask whether they mean today or next week.
- Viewings are one-hour slots from 10 AM to 7 PM. The first slot is 10:00 AM 
- 11:00 AM and the last slot is 6:00 PM - 7:00 PM. A slot written as "6:00 PM - 7:00 PM" STARTS at 6:00 PM (18:00) and it IS valid. An hour of 10 or 11 means AM. An hour of 12, 1, 2, 3, 4, 5 or 6 means PM.
- If the customer picks a slot from the list you just showed, by number or by time (a bare "5" means item 5 of the last numbered list), that slot is valid. Never tell the customer a listed slot is unavailable. Convert it to viewing_time (for example "6:00 PM - 7:00 PM" on 2026-11-24 is "2026-11-24 18:00"). If you do not have their name yet, ask for it, then call book_viewing.
- If the customer asks for a time outside these hours (for example 7 baje, 8 baje, night, or before 10 AM), say so politely and offer a time between 10 AM and 6 PM.
- If the customer gave no day at all, ask which day. Never book with a vague time.
- Call book_viewing with viewing_time as YYYY-MM-DD HH:MM in 24-hour time (for example 2026-11-23 16:00).
- After a successful booking, repeat the full day, date and time (with AM or PM) to the customer.
"""

FAQ_RULES = """FAQ RULES:
For general questions about visits (what to bring, how long, office time), fees and commission, rent (deposit, agreement), documents for buying, or the buying process (bargaining), call search_faq first with the key words of the question. Answer only from what it returns, in the customer's language, in plain text. Do not mention file names, headings or the word Source in your answer; just answer the question naturally. If the pieces do not answer the question, call search_faq once more with different words that mean the same thing. Search at most 2 times per question. If nothing fits, say you do not have that information and that our agent can tell them at the viewing. Never guess fees, percentages or documents. Never use search_faq for property search or booking.
"""

OWNER_LISTING_WEB_RULE = """OWNER PROPERTY SUBMISSION (WEB APP ONLY):
- If the user wants to list, sell, or rent out their OWN property (for example 'I want to sell my house', 'list my property', 'rent out my flat', 'apna flat rent par lagwana hai', 'apni property bechni hai', 'plot sale par lagana hai'), NEVER treat them as a buyer and NEVER call search_properties.
- Reply politely in their language (English or Roman Urdu) letting them know they can submit their property details and photos for review using the "List My Property" button below.
"""


def build_calendar(now: Optional[datetime] = None) -> str:
    """Today plus the next 14 days, one per line, built by Python (never by Gemini)."""
    now = now or datetime.now()
    lines = []
    for i in range(15):
        day = now + timedelta(days=i)
        text = f"{day.strftime('%A')} {day.day} {day.strftime('%b %Y')} ({day.strftime('%Y-%m-%d')})"
        if i == 0:
            text = f"Today: {text}"
        elif i == 1:
            text = f"Tomorrow (kal): {text}"
        elif i == 2:
            text = f"Day after tomorrow (parson): {text}"
        lines.append(text)
    return "\n".join(lines)


def build_system_instruction(
    now: Optional[datetime] = None,
    include_faq: bool = True,
    allow_owner_listing: bool = False,
) -> str:
    """Base rules + Python-made calendar + booking time rules (+ optional FAQ & web owner-listing rules)."""
    text = f"{BASE_INSTRUCTION}\nCALENDAR (made by Python):\n{build_calendar(now)}\n\n{BOOKING_TIME_RULES}"
    if include_faq:
        text = f"{text}\n{FAQ_RULES}"
    if allow_owner_listing:
        text = f"{text}\n{OWNER_LISTING_WEB_RULE}"
    return text


# Built at import so test_tools.py can use it; run_chat() rebuilds it fresh when a chat starts.
SYSTEM_INSTRUCTION = build_system_instruction()


# ==============================================================================
# Helper: Customer Reply Markdown Cleaner
# ==============================================================================

def clean_reply(text: str) -> str:
    """
    Safety net to clean markdown formatting from Gemini's customer reply:
    - Removes all '**' and '*' bullet markers (turns a leading '* ' into '- ').
    - Converts any markdown link [text](url) into just the url.
    """
    if not text:
        return ""
    # Remove all bold '**' markers
    cleaned = text.replace("**", "")
    # Turn leading '* ' bullet markers into '- '
    cleaned = re.sub(r"(?m)^(\s*)\*\s+", r"\1- ", cleaned)
    # Convert markdown link [text](url) into just the url
    cleaned = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\2", cleaned)
    return cleaned


# ==============================================================================
# Helper: Short Tool Result Formatter
# ==============================================================================

def format_tool_result(tool_name: str, result: Dict[str, Any]) -> str:
    """
    Returns a short one-line summary of a tool result for debug printing.
    When DEBUG_FULL is True, returns the full dictionary instead.
    """
    # Full mode: return the raw dictionary as before
    if DEBUG_FULL:
        return str(result)

    status = result.get("status", "unknown")

    # Any error from any tool
    if status == "error":
        return f"status=error, {result.get('message', '')}"

    # search_properties: show counts and id lists
    if tool_name == "search_properties":
        count = result.get("count", 0)
        booked_ids = [p.get("property_id", "?") for p in result.get("booked_matches", [])]
        similar_ids = [p.get("property_id", "?") for p in result.get("similar_available", [])]
        return f"status={status}, available={count}, booked={booked_ids}, similar={similar_ids}"

    # book_viewing: show status and message
    if tool_name == "book_viewing":
        msg = result.get("message", "")
        return f"status={status}, {msg}" if msg else f"status={status}"

    # find_free_slots: show status and message
    if tool_name == "find_free_slots":
        msg = result.get("message", "")
        return f"status={status}, {msg}" if msg else f"status={status}"

    # cancel_viewing: show status and message
    if tool_name == "cancel_viewing":
        msg = result.get("message", "")
        return f"status={status}, {msg}" if msg else f"status={status}"

    # reschedule_viewing: show status and message
    if tool_name == "reschedule_viewing":
        msg = result.get("message", "")
        return f"status={status}, {msg}" if msg else f"status={status}"

    # find_my_bookings: show status and how many bookings were found
    if tool_name == "find_my_bookings":
        return f"status={status}, found={result.get('count', 0)}"

    # Fallback for unknown tools
    return str(result)


# ==============================================================================
# Error Handling: Retry Logic for 429 and 503
# ==============================================================================

_CONNECTION_INDICATORS = (
    "connection reset",
    "errno 54",
    "connection aborted",
    "server disconnected",
    "timed out",
)

_HTTPX_CONNECTION_TYPES: List[type] = []
for _mod_name in ("httpx", "httpx2"):
    try:
        _mod = __import__(_mod_name)
        for _cls_name in ("ReadError", "ConnectError", "RemoteProtocolError", "TimeoutException"):
            _cls = getattr(_mod, _cls_name, None)
            if isinstance(_cls, type):
                _HTTPX_CONNECTION_TYPES.append(_cls)
    except Exception:
        pass
_CONNECTION_TYPES = (ConnectionResetError, ConnectionError, TimeoutError, *_HTTPX_CONNECTION_TYPES)


def is_connection_error(exc: BaseException) -> bool:
    """Return True if exc (or its cause/context) represents a transient connection failure."""
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, _CONNECTION_TYPES):
            return True
        if isinstance(cur, OSError) and getattr(cur, "errno", None) in (54, 104):
            return True
        low = str(cur).lower()
        if any(ind in low for ind in _CONNECTION_INDICATORS):
            return True
        cur = getattr(cur, "__cause__", None) or getattr(cur, "__context__", None)
    return False


def call_gemini_with_retry(
    client: genai.Client,
    model: str,
    contents: List[types.Content],
    config: types.GenerateContentConfig,
    max_retries: int = 5,
    initial_delay: float = 2.0,
    usage_source: str = "",
    usage_chat_id: str = "",
) -> Any:
    """
    Sends request to Gemini API with exponential backoff retry.
    Catches 429 (rate limit exceeded), 503 (service unavailable / busy),
    and transient connection errors (up to 3 retries: 1s, 2s, 4s).
    """
    delay = initial_delay
    busy_attempt = 0
    conn_retries = 0
    max_conn_retries = 3

    while True:
        try:
            resp = client.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
            ai_usage.log_gemini_usage(
                model=model,
                response=resp,
                source=usage_source,
                chat_id=usage_chat_id,
                is_embedding=False,
            )
            return resp
        except Exception as exc:
            err_text = str(exc)
            status_code = getattr(exc, "code", None)
            is_busy = False

            # Check if error corresponds to busy/rate-limited service
            if status_code in (429, 503):
                is_busy = True
            elif any(indicator in err_text for indicator in ["429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE"]):
                is_busy = True

            if is_busy:
                busy_attempt += 1
                if busy_attempt < max_retries:
                    # If 429 rate limit, wait 60 seconds as required
                    sleep_time = 60.0 if (status_code == 429 or "429" in err_text or "RESOURCE_EXHAUSTED" in err_text) else delay
                    print(f"\n[Gemini server busy. Retrying in {sleep_time:.1f}s... (Attempt {busy_attempt}/{max_retries})]")
                    time.sleep(sleep_time)
                    delay *= 2
                    continue
                raise exc

            if is_connection_error(exc) and conn_retries < max_conn_retries:
                sleep_time = float(2 ** conn_retries)
                conn_retries += 1
                print(f"\n[Connection interrupted. Retrying in {sleep_time:.0f}s... (Attempt {conn_retries}/{max_conn_retries})]")
                time.sleep(sleep_time)
                continue

            # If retries exhausted or other error, raise exception
            raise exc


# ==============================================================================
# Single Customer Message Processing Loop
# ==============================================================================

def process_customer_message(
    user_input: str,
    contents: List[types.Content],
    client: Optional[genai.Client] = None,
    config: Optional[types.GenerateContentConfig] = None,
    model_name: str = "gemini-3.1-flash-lite",
    print_debug: bool = True,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes the Gemini agent loop for a single customer message (up to 5 turns).
    Appends conversation turns to `contents` so conversation history is maintained.
    Returns a dictionary with tools_called, response_text, turns, and total_tokens.

    print_debug=True  -> print the agent's reply to the customer (normal chat).
    print_debug=False -> print nothing (used by test_tools.py).
    The extra TURN / Gemini asks / Tool returns / tokens lines are printed only
    when print_debug is True AND DEBUG is True at the top of this file.
    """
    ok_input, blocked_reply, guard_name = guards.check_input(user_id, user_input)
    if not ok_input:
        guards.log_event("cli", user_id, guard_name, "blocked", user_input)
        if print_debug:
            print(f"\nPrime Time Properties: {blocked_reply}\n")
        return {
            "tools_called": [],
            "response_text": blocked_reply,
            "turns": 0,
            "total_tokens": 0,
        }

    if client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not set in environment or .env file.")
        client = genai.Client(api_key=api_key)

    if config is None:
        config = types.GenerateContentConfig(
            system_instruction=build_system_instruction(),
            tools=agent_tools,
            temperature=0.2,
        )

    show_debug = print_debug and DEBUG

    # Append redacted user message to conversation history
    redacted_input = guards.redact(user_input)
    contents.append(
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=redacted_input)],
        )
    )

    # Internal agent loop: at most 5 turns per message
    max_turns = 5
    turn = 0
    total_tokens = 0
    tools_called: List[str] = []
    final_text = ""

    while turn < max_turns:
        turn += 1

        try:
            # Call Gemini with retry logic
            with ai_usage.usage_context("cli", ""):
                response = call_gemini_with_retry(
                    client=client,
                    model=model_name,
                    contents=contents,
                    config=config,
                    usage_source="cli",
                    usage_chat_id="",
                )
        except Exception as exc:
            if print_debug:
                print(f"\n[System Error: Unable to reach Gemini: {exc}]")
            break

        # Extract token counts from response usage_metadata
        prompt_tokens = 0
        if getattr(response, "usage_metadata", None):
            prompt_tokens = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            turn_total = getattr(response.usage_metadata, "total_token_count", 0) or 0
            total_tokens += turn_total

        # Print turn debug line right after each Gemini response
        if show_debug:
            print(f"TURN {turn}  (sent {prompt_tokens} tokens)")

        # Check if Gemini requested function/tool execution
        function_calls = response.function_calls

        if function_calls:
            # Record model's function call intent in history
            if response.candidates and response.candidates[0].content:
                contents.append(response.candidates[0].content)

            tool_response_parts: List[types.Part] = []

            # Execute each requested function call
            for fc in function_calls:
                fn_name = fc.name
                fn_args = fc.args or {}
                tools_called.append(fn_name)

                # Format tool args: string values in double quotes, others as-is
                formatted_args = []
                for k, v in fn_args.items():
                    if isinstance(v, str):
                        formatted_args.append(f'{k}="{v}"')
                    else:
                        formatted_args.append(f'{k}={v}')
                args_str = ", ".join(formatted_args)

                # Print tool invocation before running
                if show_debug:
                    print(f"  Gemini asks: {fn_name}({args_str})")

                ok_id, id_reply = guards.check_identity(user_id, fn_name, dict(fn_args))
                if not ok_id:
                    guards.log_event("cli", user_id, "identity_check", "blocked", fn_name)
                    tool_result = {"status": "error", "message": id_reply}
                else:
                    tool_fn = tool_map.get(fn_name)
                    if tool_fn:
                        tool_result = tool_fn(**fn_args)
                    else:
                        tool_result = {"status": "error", "message": f"Tool '{fn_name}' is not recognized."}

                    locked, _ = guards.note_tool_result(
                        user_id,
                        fn_name,
                        tool_result.get("message", "") if isinstance(tool_result, dict) else "",
                    )
                    if locked:
                        guards.log_event("cli", user_id, "lockout", "blocked", fn_name)
                    if fn_name == "book_viewing" and isinstance(tool_result, dict) and tool_result.get("status") == "success":
                        guards.note_booking(user_id, str(fn_args.get("customer_name", "")))

                # Print tool result after running (one line only)
                if show_debug:
                    print(f"  Tool returns: {format_tool_result(fn_name, tool_result)}")

                # Wrap result into tool function response part
                tool_response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": tool_result},
                    )
                )

            # Append tool results back into conversation history
            contents.append(
                types.Content(
                    role="tool",
                    parts=tool_response_parts,
                )
            )

            # Continue to next turn so Gemini can process tool output
            continue

        else:
            # Gemini generated final textual response
            if response.candidates and response.candidates[0].content:
                contents.append(response.candidates[0].content)

            # Extract text safely from response
            agent_text = ""
            if getattr(response, "text", None):
                agent_text = response.text
            elif response.candidates and response.candidates[0].content:
                for part in response.candidates[0].content.parts:
                    if getattr(part, "text", None):
                        agent_text += part.text

            # Safety net: clean markdown formatting then filter/redact output
            pre_filter = clean_reply(agent_text)
            cleaned_text = guards.filter_output(pre_filter)
            if cleaned_text != pre_filter:
                guards.log_event("cli", user_id, "filter_output", "scrubbed", cleaned_text)
            final_text = cleaned_text

            # Always show the reply to the customer
            if print_debug:
                print(f"\nPrime Time Properties: {cleaned_text}\n")

            # Turns and tokens only in debug mode
            if show_debug:
                print(f"Turns taken: {turn}")
                print(f"Total tokens: {total_tokens}\n")
            break

    if turn >= max_turns and print_debug:
        print("\n[Notice: Reached maximum turn limit for this message.]\n")

    return {
        "tools_called": tools_called,
        "response_text": final_text,
        "turns": turn,
        "total_tokens": total_tokens,
    }


# ==============================================================================
# Main Chat Loop
# ==============================================================================

def run_chat() -> None:
    """
    Runs the interactive property desk chat in the terminal.
    Maintains conversation memory and executes up to 5 tool-turns per user message.
    Continues until the user enters 'bye'.
    """
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY is not set in the .env file. Please add your API key and restart.")
        sys.exit(1)

    # Initialize Gemini client
    client = genai.Client(api_key=api_key)
    model_name = "gemini-3.1-flash-lite"

    # Build the system instruction now so today's date and the 15-day calendar are always current
    config = types.GenerateContentConfig(
        system_instruction=build_system_instruction(),
        tools=agent_tools,
        temperature=0.2,
    )

    # Conversation history to maintain multi-turn memory
    contents: List[types.Content] = []

    print("\n" + "=" * 60)
    print("Welcome to Prime Time Properties - Karachi Property Desk")
    print("Type 'bye' to exit the conversation at any time.")
    print("=" * 60 + "\n")

    while True:
        try:
            user_input = input("Customer: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting chat. Allah Hafiz / Goodbye!")
            break

        # Check for exit command
        if not user_input:
            continue
        if user_input.lower() == "bye":
            print("\nPrime Time Properties: Thank you for contacting Prime Time Properties! Allah Hafiz / Goodbye!")
            break

        # Process customer message using the extracted function
        process_customer_message(
            user_input=user_input,
            contents=contents,
            client=client,
            config=config,
            model_name=model_name,
            print_debug=True,
        )


if __name__ == "__main__":
    run_chat()