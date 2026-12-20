# Desk Server (`desk_server.py`) — Read-First Guide

## What It Is

**Desk Server** is the MCP (Model Context Protocol) server for **Prime Time Properties**. It wraps the existing viewing desk functions in `agent.py`, the FAQ hybrid search in `rag_hybrid.py` (`property_docs/faqs.md`), and the tool contracts in `brain.py` behind one consistent server so customer apps, MCP Inspector, and staff tools all share the exact same business rules and CSV files (`properties.csv`, `agents.csv`, `agent_slots.csv`, `viewings.csv`, `viewings_log.csv`, `staff_alerts.log`).

- Every tool uses a `desk_` prefix (`desk_search_properties`, `desk_book_viewing`, `desk_search_faq`, etc.).
- Both the Slack bot (`slack_bot.py`, via `desk_search_faq`) and the Streamlit app (`app.py`, via `search_faq`) answer customer FAQ questions from `property_docs/faqs.md`.
- Write operations inside the server process share a single `threading.Lock`.
- Customer tools never expose agent schedules, other customers' names, or `staff_alerts.log` (the assigned agent's name is returned only after a confirmed booking or reschedule).
- Price changes, property deletion, payments, price negotiation, and customer messaging tools do not exist on this server.

---

## Two Doors, Two Keys

| Door | Audience | Transport | Command | Required `.env` Key | Tools Exposed |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Customer Door** | Customer apps / bots | Streamable HTTP (`http://127.0.0.1:8765/mcp`) | `uv run python desk_server.py --http` | `DESK_SERVER_TOKEN` (32+ chars, sent as `Authorization: Bearer <token>`) | 7 customer tools only |
| **Staff Door** | Staff / local admin MCP client | `stdio` | `uv run python desk_server.py --role staff --admin-key <key>` | `DESK_ADMIN_KEY` (matched with `hmac.compare_digest`) | All 9 tools (7 customer + 2 staff) |

Calling a staff tool (such as `desk_set_property_status`) or any non-existent tool (such as `issue_refund`) on the HTTP Customer Door returns `Unknown tool: ...`.

---

## Tools Reference (Example Calls & Answers)

| Tool | Door | Mode | Purpose |
| :--- | :--- | :--- | :--- |
| `desk_search_properties` | Both | Read-only | Search available Karachi listings (and similar options if a queried ID is booked) |
| `desk_find_free_slots` | Both | Read-only | Check combined free 1-hour viewing slots for a property's area on a date |
| `desk_book_viewing` | Both | Write | Book a viewing slot and log a staff alert |
| `desk_find_my_bookings` | Both | Read-only | Look up a customer's own upcoming bookings by name |
| `desk_cancel_viewing` | Both | Write | Cancel a future booked viewing and free the slot |
| `desk_reschedule_viewing` | Both | Write | Move an existing future viewing to a new time |
| `desk_search_faq` | Both | Read-only | Search `property_docs/faqs.md` (arguments validated; FAQ text fenced & output-filtered) |
| `desk_set_property_status` | Staff only | Write | Set property status to `'available'` or `'booked'` |
| `desk_staff_overview` | Staff only | Read-only | List upcoming booked viewings with customer, property, and agent |

### Customer Tools (Both Doors)

#### 1. `desk_search_properties`
Search available properties in Karachi by `area`, `type`, `listing` (`"rent"` or `"sale"`), `max_budget`, or a specific `property_id`.

- **Example call:**
  ```json
  {
    "area": "Clifton",
    "listing": "rent"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "count": 4,
    "properties": [
      {
        "property_id": "109",
        "area": "Clifton",
        "type": "flat",
        "listing": "rent",
        "bedrooms": 3,
        "price_pkr": 220000,
        "status": "available",
        "listing_url": "https://www.zameen.com/sample/109"
      }
    ],
    "booked_matches": [],
    "similar_available": [],
    "message": "Found 4 available property/properties."
  }
  ```

#### 2. `desk_find_free_slots`
List combined one-hour free viewing slots for a property's area on a `YYYY-MM-DD` date (never includes agent names).

- **Example call:**
  ```json
  {
    "property_id": "109",
    "date": "2026-12-12"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "property_id": "109",
    "date": "2026-12-12",
    "slots": [
      "10:00 AM - 11:00 AM",
      "11:00 AM - 12:00 PM"
    ],
    "free_slots": "1. 10:00 AM - 11:00 AM\n2. 11:00 AM - 12:00 PM",
    "message": "Available viewing slots for 2026-12-12:\n1. 10:00 AM - 11:00 AM\n2. 11:00 AM - 12:00 PM"
  }
  ```

#### 3. `desk_book_viewing`
Book a one-hour viewing between `10:00` and `18:00` (`YYYY-MM-DD HH:MM`), reserve the agent slot, append to `viewings.csv`, and log an alert to `staff_alerts.log`.

- **Example call:**
  ```json
  {
    "customer_name": "Ayesha Khan",
    "property_id": "109",
    "viewing_time": "2026-12-12 16:00"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "message": "Viewing confirmed for Ayesha Khan for Property ID 109 on Sat 12 Dec 2026 - 4:00 PM.",
    "agent_name": "Sara",
    "property_details": {
      "property_id": "109",
      "area": "Clifton",
      "type": "flat",
      "listing": "rent",
      "bedrooms": 3,
      "price_pkr": 220000,
      "status": "available"
    }
  }
  ```

#### 4. `desk_find_my_bookings`
Look up a customer's own upcoming bookings by name (read-only; never returns agent names or other customers' bookings).

- **Example call:**
  ```json
  {
    "customer_name": "Ayesha Khan"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "count": 1,
    "bookings": [
      {
        "property_id": "109",
        "property": "Clifton - 3 Bed Flat (Rent)",
        "viewing_time": "Sat 12 Dec 2026 - 4:00 PM"
      }
    ],
    "message": "Upcoming booked viewings for Ayesha Khan:\n1. Property 109 (Clifton - 3 Bed Flat (Rent)) on Sat 12 Dec 2026 - 4:00 PM\nTell the customer these bookings (property, day, date and time with AM or PM). Do not mention agents."
  }
  ```

#### 5. `desk_cancel_viewing`
Cancel a customer's future booked viewing, free the slot, and mark `viewings.csv` cancelled.

- **Example call:**
  ```json
  {
    "customer_name": "Ayesha Khan",
    "property_id": "109"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "message": "Your viewing for Property ID 109 on Sat 12 Dec 2026 - 4:00 PM has been successfully cancelled."
  }
  ```

#### 6. `desk_reschedule_viewing`
Move an existing future viewing to a new `YYYY-MM-DD HH:MM` slot (same agent by default, or another covering agent if `different_agent` is `true`).

- **Example call:**
  ```json
  {
    "customer_name": "Ayesha Khan",
    "property_id": "109",
    "new_time": "2026-12-13 11:00",
    "different_agent": false
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "message": "Viewing for Property ID 109 has been rescheduled to Sun 13 Dec 2026 - 11:00 AM. Our agent Sara will contact you.",
    "agent_name": "Sara",
    "property_details": {
      "property_id": "109",
      "area": "Clifton",
      "type": "flat",
      "listing": "rent",
      "bedrooms": 3,
      "price_pkr": 220000,
      "status": "available"
    }
  }
  ```

#### 7. `desk_search_faq`
Read-only hybrid search over `property_docs/faqs.md` for general questions (visits, fees/commission, rent deposit/agreement, buying documents, bargaining). The `query` argument is validated (max 80 chars, no control characters or injection patterns), returned FAQ pieces are fenced against prompt-injection lines (`fence_untrusted`), and string fields pass through `guards.filter_output`.

- **Example call:**
  ```json
  {
    "query": "commission kitna hai"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "count": 3,
    "search_mode": "hybrid",
    "results": [
      {
        "source": "faqs.md",
        "heading": "Aap ka commission kitna hai?",
        "text": "Khareedari ya farokht par commission 1% hai. Rent par commission aadhe mahine ke kiraye ke barabar hai. Commission sirf deal mukammal hone par liya jata hai."
      }
    ]
  }
  ```

---

### Staff-Only Tools (`--role staff` stdio only)

#### 8. `desk_set_property_status`
Update a property's status in `properties.csv` to `"available"` or `"booked"` and log the change to `staff_alerts.log`.

- **Example call:**
  ```json
  {
    "property_id": "109",
    "status": "booked"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "property_id": "109",
    "previous_status": "available",
    "new_status": "booked",
    "message": "Property 109 status updated from 'available' to 'booked'."
  }
  ```

#### 9. `desk_staff_overview`
Read-only list of upcoming booked viewings (optionally filtered by `date` in `YYYY-MM-DD`) including customer name, property, and assigned agent.

- **Example call:**
  ```json
  {
    "date": "2026-12-12"
  }
  ```
- **Example answer:**
  ```json
  {
    "status": "success",
    "date": "2026-12-12",
    "count": 1,
    "bookings": [
      {
        "customer_name": "Ayesha Khan",
        "property_id": "109",
        "property_name": "Clifton - 3 Bed Flat (Rent)",
        "agent_name": "Sara",
        "date": "2026-12-12",
        "time": "16:00",
        "viewing_time": "Sat 12 Dec 2026 - 4:00 PM"
      }
    ],
    "message": "Upcoming booked viewings for 2026-12-12:\n1. Sat 12 Dec 2026 - 4:00 PM | Property 109 (Clifton - 3 Bed Flat (Rent)) | Customer: Ayesha Khan | Agent: Sara"
  }
  ```

---

## Errors Table

| Error / Response | What Went Wrong & What To Do |
| :--- | :--- |
| HTTP `401 Unauthorized` | `Authorization: Bearer <DESK_SERVER_TOKEN>` is missing or does not match `.env`. Send the exact token from `DESK_SERVER_TOKEN`. |
| Server exits with code `1` on `--http` | `DESK_SERVER_TOKEN` is missing or shorter than 32 characters. Generate a 64-char hex token and add it to `.env`. |
| Server exits with code `1` on `--role staff` | `DESK_ADMIN_KEY` is missing in `.env`, or `--admin-key` does not match `DESK_ADMIN_KEY`. Fix `.env` or the CLI flag and restart. |
| `Unknown tool: <name>` | You called a staff-only tool over the HTTP door or a tool that does not exist (such as `issue_refund`). Use `list_tools()` to check the allowed menu. |
| `No future booked viewing found for that name and property ID. Please confirm your full name and property ID.` | Either the booking does not exist or the customer name does not match. Both cases intentionally return the same message; ask the customer to verify their exact full name and property ID. |
| `Customer name is missing or is only a placeholder...` | A placeholder like `Customer`, `Guest`, or `User` was passed. Ask the customer for their real full name. |
| `The requested viewing time '...' is not available ...` | The slot is taken, off-the-hour, or outside agent hours. Present the numbered alternative `free_slots` from the error payload and ask which slot the customer prefers. |
| `Viewings run from 10 AM to 7 PM and the last viewing starts at 6 PM...` | Time was outside `10:00`–`18:00`. Ask the customer for an hour between 10 AM and 6 PM. |
| `Invalid status '...'. Status must be 'available' or 'booked'...` | `desk_set_property_status` received a value other than `'available'` or `'booked'`. Re-call with `'available'` or `'booked'`. |
| `date must be in YYYY-MM-DD format...` | Invalid `date` format passed to `desk_find_free_slots` or `desk_staff_overview`. Re-call using `YYYY-MM-DD` (or omit `date` for `desk_staff_overview`). |

---

## Environment Variables (`.env` Names Only)

Copy `.env.example` to `.env` and fill in strong random values (never commit `.env` or paste real keys into code or docs):

- `DESK_ADMIN_KEY` — shared secret required by `--role staff --admin-key ...`
- `DESK_SERVER_TOKEN` — bearer token (minimum 32 characters) required by `--http`

Generate random keys with:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

---

## How to Run Both Doors

1. **Customer Door (Streamable HTTP on `http://127.0.0.1:8765/mcp`)**
   ```bash
   uv run python desk_server.py --http
   ```

2. **Staff Door (stdio)**
   ```bash
   uv run python desk_server.py --role staff --admin-key "<YOUR_DESK_ADMIN_KEY>"
   ```

---

## How to Connect

### 1. Python Client (`desk_client.py`)
With the HTTP server running in one terminal (`uv run python desk_server.py --http`):
```bash
uv run python desk_client.py
```
To test the stdio staff door (`list_tools()` showing all 9 tools):
```bash
uv run python desk_client.py --staff
```

### 2. MCP Inspector
Launch MCP Inspector against the stdio staff door:
```bash
npx @modelcontextprotocol/inspector uv run python desk_server.py --role staff --admin-key "<YOUR_DESK_ADMIN_KEY>"
```
Or open `npx @modelcontextprotocol/inspector` and connect via **Streamable HTTP** to `http://127.0.0.1:8765/mcp` with header `Authorization: Bearer <YOUR_DESK_SERVER_TOKEN>`.

### 3. MCP-Capable IDE (e.g., Claude Desktop / Cursor / VS Code / Antigravity)
For the **Staff Door (stdio)** in your MCP client config (using placeholders, never hardcode real keys in shared files):
```json
{
  "mcpServers": {
    "property-desk-staff": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/property_desk",
        "python",
        "desk_server.py",
        "--role",
        "staff",
        "--admin-key",
        "<YOUR_DESK_ADMIN_KEY>"
      ]
    }
  }
}
```
For a **Customer HTTP MCP client**:
```json
{
  "mcpServers": {
    "property-desk-customer": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_DESK_SERVER_TOKEN>"
      }
    }
  }
}
```

---

## Honest Limits

1. **Names cannot be verified:** Anyone who knows a customer's name and property ID can look up (`desk_find_my_bookings`), reschedule (`desk_reschedule_viewing`), or cancel (`desk_cancel_viewing`) that viewing.
2. **"Staff only" means whoever holds `DESK_ADMIN_KEY`:** There is no per-user staff login or role directory—possession of the admin key grants access to all 9 tools.
3. **Bookings are not approved by staff first:** Confirmed bookings are written directly to `agent_slots.csv` and `viewings.csv` and only logged afterward to `staff_alerts.log`.
4. **Concurrent writes from Streamlit/admin are possible:** The `threading.Lock` only serializes write tools inside the single `desk_server.py` process; `app.py` (Streamlit) and `admin.py` can still read/write the same CSV files at the same time.
5. **CSV is not a database:** There are no ACID transactions, row-level locks, or multi-process concurrency guarantees.
6. **No payments, price changes, or negotiation:** Payment collection, refunds, price updates, property deletion, and direct customer messaging are intentionally excluded.
7. **Command-line admin key visibility:** Passing `--admin-key <key>` on the command line makes the key visible to local users/processes via process listings (`ps`).
