"""
agent.py - Tool functions and CSV data helpers for Prime Time Properties viewing agent.

This file holds ONLY:
1. CSV helper functions to read and update properties.csv and viewings.csv.
2. The search_properties tool function.
3. The book_viewing tool function (with input validation and human-in-the-loop approval).
4. Entry point to launch the chat by calling run_chat() from brain.py.
"""

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Base directory for resolving file paths reliably
BASE_DIR = Path(__file__).resolve().parent
PROPERTIES_CSV = BASE_DIR / "properties.csv"
VIEWINGS_CSV = BASE_DIR / "viewings.csv"

# Price tolerance range for finding similar properties (20% above or below)
SIMILAR_PRICE_RANGE = 0.20

# Office hours are 10 AM to 7 PM and a viewing takes about one hour,
# so the earliest viewing starts at 10:00 and the latest starts at 18:00 (6 PM).
VIEWING_FIRST_START = "10:00"
VIEWING_LAST_START = "18:00"
VIEWING_TIME_FORMAT = "%Y-%m-%d %H:%M"


# ==============================================================================
# Viewing Time Helpers
# ==============================================================================

def format_viewing_time(dt: datetime) -> str:
    """Readable text saved in viewings.csv and shown to staff, e.g. 'Mon 23 Nov 2026 - 4:00 PM'."""
    hour12 = dt.hour % 12 or 12
    am_pm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b %Y')} - {hour12}:{dt.minute:02d} {am_pm}"


def make_property_name(prop: Dict[str, Any]) -> str:
    """Readable property name built from properties.csv, e.g. 'DHA Phase 6 - 2 Bed Flat (Rent)'."""
    return f"{prop['area']} - {prop['bedrooms']} Bed {str(prop['type']).title()} ({str(prop['listing']).title()})"


def validate_viewing_time(viewing_time: str) -> Tuple[Optional[datetime], Optional[str]]:
    """
    Checks viewing_time is exactly 'YYYY-MM-DD HH:MM' (24-hour), not in the past,
    and inside office viewing hours. Returns (datetime, None) if valid,
    or (None, error_message) if not.
    """
    try:
        dt = datetime.strptime(str(viewing_time).strip(), VIEWING_TIME_FORMAT)
    except ValueError:
        return None, (
            "viewing_time must be exactly YYYY-MM-DD HH:MM in 24-hour time, for example "
            "2026-11-23 16:00. Ask the customer for the exact date and the time (AM or PM)."
        )

    if dt <= datetime.now():
        return None, "That date and time has already passed. Ask the customer for a future date and time."

    first = datetime.strptime(VIEWING_FIRST_START, "%H:%M").time()
    last = datetime.strptime(VIEWING_LAST_START, "%H:%M").time()
    if not (first <= dt.time() <= last):
        return None, (
            "Viewings run from 10 AM to 7 PM and the last viewing starts at 6 PM. "
            "Offer the customer a time between 10 AM and 6 PM."
        )

    return dt, None


# ==============================================================================
# CSV Helper Functions
# ==============================================================================

def load_properties() -> List[Dict[str, Any]]:
    """
    Read all rows from properties.csv into a list of dictionaries.
    Parses bedrooms and price_pkr to integers for accurate comparisons.
    Loads listing_url (defaults to empty string if missing).
    """
    if not PROPERTIES_CSV.exists():
        raise FileNotFoundError(f"properties.csv not found at {PROPERTIES_CSV}")

    properties = []
    with open(PROPERTIES_CSV, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bedrooms_raw = row["bedrooms"].strip()
            price_raw = row["price_pkr"].strip()
            listing_url_raw = row.get("listing_url", "")
            properties.append({
                "property_id": str(row["property_id"]).strip(),
                "area": row["area"].strip(),
                "type": row["type"].strip().lower(),
                "listing": row["listing"].strip().lower(),
                "bedrooms": int(bedrooms_raw) if bedrooms_raw.isdigit() else bedrooms_raw,
                "price_pkr": int(price_raw) if price_raw.isdigit() else price_raw,
                "status": row["status"].strip().lower(),
                "listing_url": listing_url_raw.strip() if listing_url_raw else "",
            })
    return properties


def save_properties(properties: List[Dict[str, Any]]) -> None:
    """
    Write the complete list of property dictionaries back to properties.csv.
    Preserves all columns including listing_url.
    """
    fieldnames = ["property_id", "area", "type", "listing", "bedrooms", "price_pkr", "status", "listing_url"]
    with open(PROPERTIES_CSV, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for prop in properties:
            writer.writerow({
                "property_id": prop["property_id"],
                "area": prop["area"],
                "type": prop["type"],
                "listing": prop["listing"],
                "bedrooms": prop["bedrooms"],
                "price_pkr": prop["price_pkr"],
                "status": prop["status"],
                "listing_url": prop.get("listing_url", ""),
            })


def append_viewing(customer_name: str, property_id: str, property_name: str, viewing_time: str) -> None:
    """
    Append a new booking record to viewings.csv with a timestamp.
    Creates the CSV file with headers if it does not already exist.
    """
    file_exists = VIEWINGS_CSV.exists()
    booked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with open(VIEWINGS_CSV, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists or VIEWINGS_CSV.stat().st_size == 0:
            writer.writerow(["customer_name", "property_id", "property_name", "viewing_time", "booked_at"])
        writer.writerow([customer_name.strip(), str(property_id).strip(), property_name, viewing_time.strip(), booked_at])


# ==============================================================================
# Tool 1: search_properties
# ==============================================================================

def search_properties(
    area: Optional[str] = None,
    type: Optional[str] = None,
    listing: Optional[str] = None,
    max_budget: Optional[int] = None,
    property_id: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Reads properties.csv and returns matching properties with status 'available'.
    All parameters are optional. If a booked property is queried, its details
    and similar available alternatives are included in the return dictionary.
    Returns an error dictionary instead of crashing if any error occurs.
    """
    try:
        properties = load_properties()

        # Parse and sanitize max_budget input
        parsed_budget = None
        if max_budget is not None:
            try:
                # Handle possible string numbers with commas
                sanitized_budget = str(max_budget).replace(",", "").strip()
                parsed_budget = int(float(sanitized_budget))
            except ValueError:
                return {
                    "status": "error",
                    "message": f"Invalid budget value '{max_budget}'. Budget must be a numeric value in PKR.",
                }

        matching_available = []
        matching_booked = []

        for p in properties:
            # Filter by specific property_id if provided
            if property_id is not None and str(p["property_id"]).lower() != str(property_id).strip().lower():
                continue

            # Filter by area (case-insensitive substring match to handle variations)
            if area is not None and area.strip().lower() not in p["area"].lower():
                continue

            # Filter by type (flat, house, portion)
            if type is not None and type.strip().lower() != p["type"]:
                continue

            # Filter by listing (rent or sale)
            if listing is not None and listing.strip().lower() != p["listing"]:
                continue

            # Filter by budget limit in PKR
            if parsed_budget is not None and isinstance(p["price_pkr"], int):
                if p["price_pkr"] > parsed_budget:
                    continue

            # Separate into available and booked lists
            if p["status"] == "available":
                matching_available.append(p)
            else:
                matching_booked.append(p)

        # If a requested property is booked, find similar available properties based on rules
        similar_available = []
        if (property_id is not None or len(matching_booked) > 0) and not matching_available and matching_booked:
            booked_prop = matching_booked[0]
            booked_listing = booked_prop.get("listing", "").strip().lower()
            booked_price = booked_prop.get("price_pkr")
            booked_area = booked_prop.get("area", "").strip().lower()
            booked_type = booked_prop.get("type", "").strip().lower()

            if isinstance(booked_price, (int, float)):
                # Calculate the 20% price boundary using SIMILAR_PRICE_RANGE
                min_price = booked_price * (1.0 - SIMILAR_PRICE_RANGE)
                max_price = booked_price * (1.0 + SIMILAR_PRICE_RANGE)

                qualified = []
                for p in properties:
                    # Rule 1: Only consider status 'available' and SAME listing (rent/sale)
                    if p.get("status") != "available" or p.get("listing") != booked_listing:
                        continue

                    # Rule 2: Price must be within 20% above or below booked property's price
                    p_price = p.get("price_pkr")
                    if not isinstance(p_price, (int, float)) or not (min_price <= p_price <= max_price):
                        continue

                    qualified.append(p)

                # Rule 3: Sort by same area first, then same type, then smallest price difference
                def sort_key(p: Dict[str, Any]) -> tuple:
                    is_same_area = (p.get("area", "").strip().lower() == booked_area)
                    is_same_type = (p.get("type", "").strip().lower() == booked_type)
                    price_diff = abs(p.get("price_pkr", 0) - booked_price)
                    return (
                        0 if is_same_area else 1,   # Same area first
                        0 if is_same_type else 1,   # Same type second
                        price_diff                  # Smallest price difference third
                    )

                qualified.sort(key=sort_key)

                # Rule 4: Add 'area_match' field (true or false) to each similar property
                for p in qualified[:3]:
                    prop_copy = dict(p)
                    prop_copy["area_match"] = (p.get("area", "").strip().lower() == booked_area)
                    similar_available.append(prop_copy)

            # Rule 5: If nothing qualifies, similar_available remains an empty list []

        return {
            "status": "success",
            "count": len(matching_available),
            "properties": matching_available,
            "booked_matches": matching_booked,
            "similar_available": similar_available,
            "message": (
                f"Found {len(matching_available)} available property/properties."
                if matching_available
                else "No available properties matched your exact criteria."
            ),
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Search failed due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Tool 2: book_viewing
# ==============================================================================

def book_viewing(
    customer_name: Optional[str] = None,
    property_id: Optional[str] = None,
    viewing_time: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Schedules an in-person property viewing appointment.
    Validates all inputs (including the fixed viewing time format and office hours),
    ensures the property exists and is available,
    prompts a human staff member in the terminal for approval (y/n),
    appends the viewing to viewings.csv, and marks the property as 'booked'
    in properties.csv.
    Returns an error dictionary instead of crashing on any failure.
    """
    try:
        # Check 1: Ensure customer_name is provided and not empty
        if not customer_name or not str(customer_name).strip():
            return {
                "status": "error",
                "message": "Customer name is missing. Please provide your full name to book a viewing.",
            }

        # Check 2: Ensure property_id is provided
        if not property_id or not str(property_id).strip():
            return {
                "status": "error",
                "message": "Property ID is missing. Please specify which property you would like to book a viewing for.",
            }

        # Check 3: Ensure viewing_time is provided and not empty
        if not viewing_time or not str(viewing_time).strip():
            return {
                "status": "error",
                "message": "Viewing time is missing. Please provide a preferred date and time for the viewing.",
            }

        # Check 3b: Fixed format, not in the past, inside office hours
        viewing_dt, time_error = validate_viewing_time(viewing_time)
        if time_error:
            return {"status": "error", "message": time_error}
        viewing_time_readable = format_viewing_time(viewing_dt)

        # Check 4: Verify property existence in properties.csv
        properties = load_properties()
        target_property = None
        for p in properties:
            if str(p["property_id"]).strip() == str(property_id).strip():
                target_property = p
                break

        if target_property is None:
            return {
                "status": "error",
                "message": f"Property ID '{property_id}' does not exist in our listings.",
            }

        # Check 5: Verify property availability status
        if target_property["status"] != "available":
            return {
                "status": "error",
                "message": f"Property ID '{property_id}' is already booked and not available for new viewings.",
            }

        # Check 6: Terminal human-in-the-loop approval
        # Print viewing details and prompt staff for confirmation
        price_display = (
            f"PKR {target_property['price_pkr']:,}"
            if isinstance(target_property["price_pkr"], int)
            else f"PKR {target_property['price_pkr']}"
        )

        print("\n" + "=" * 55)
        print(">>> STAFF APPROVAL REQUIRED FOR PROPERTY VIEWING <<<")
        print(f"Customer Name : {customer_name.strip()}")
        print(f"Property      : {target_property['property_id']} - {make_property_name(target_property)}, {price_display}")
        print(f"Viewing Time  : {viewing_time_readable}")
        print("=" * 55)

        try:
            choice = input("Approve? (y/n): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            choice = "n"

        # Only 'y' proceeds; any other input or empty response returns refused
        if choice != "y":
            return {
                "status": "refused by staff",
                "message": "Viewing request was not approved by Prime Time Properties staff.",
            }

        # Check 7: Update property status to 'booked' in properties.csv
        target_property["status"] = "booked"
        save_properties(properties)

        # Check 8: Add viewing record to viewings.csv (readable fixed format, with property name)
        append_viewing(
            customer_name,
            str(target_property["property_id"]),
            make_property_name(target_property),
            viewing_time_readable,
        )

        return {
            "status": "success",
            "message": (
                f"Viewing confirmed for {customer_name.strip()} for Property ID "
                f"{target_property['property_id']} on {viewing_time_readable}."
            ),
            "property_details": target_property,
        }

    except Exception as exc:
        return {
            "status": "error",
            "message": f"Booking failed due to unexpected error: {str(exc)}",
        }


# ==============================================================================
# Entry point: Run interactive chat via brain.py
# ==============================================================================
if __name__ == "__main__":
    from brain import run_chat

    run_chat()