"""
listings.py - Owner property submission, review queue, PII isolation, and safe photo processing.

Stores pending property metadata in listings_data/pending_listings.csv and owner PII
in listings_data/listing_owners.csv (both gitignored). Properties enter properties.csv
ONLY when approved by the Owner (Super Admin), without exposing owner contact info.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import secrets
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from PIL import Image, ImageOps, UnidentifiedImageError

import agent
import durable

BASE_DIR = Path(__file__).resolve().parent
LISTINGS_DATA_DIR = BASE_DIR / "listings_data"
PENDING_LISTINGS_CSV = LISTINGS_DATA_DIR / "pending_listings.csv"
LISTING_OWNERS_CSV = LISTINGS_DATA_DIR / "listing_owners.csv"
UPLOADS_DIR = BASE_DIR / "uploads"
PROPERTY_EDITS_LOG = BASE_DIR / "property_edits.log"

PENDING_FIELDNAMES = [
    "listing_id",
    "listing",
    "type",
    "area",
    "price_pkr",
    "size_sqft",
    "bedrooms",
    "bathrooms",
    "photo_files",
    "status",
    "created_at",
    "reviewed_at",
    "approved_property_id",
]

OWNER_FIELDNAMES = [
    "listing_id",
    "owner_name",
    "owner_phone",
]

ALLOWED_LISTINGS = ("rent", "sale")
ALLOWED_TYPES = ("flat", "house", "portion", "plot")
ALLOWED_PROPERTY_STATUSES = ("available", "booked")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png"}
ALLOWED_PIL_FORMATS = {"JPEG", "PNG"}

MIN_PHOTOS = 1
MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 5 * 1024 * 1024
FULL_MAX_EDGE = 1600
THUMB_MAX_EDGE = 800
LISTING_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_DECISION_THREAD_LOCK = threading.RLock()


@contextmanager
def _locked_decision_section() -> Iterator[None]:
    """Serialize listing approve/reject transitions across threads and processes."""
    with _DECISION_THREAD_LOCK:
        LISTINGS_DATA_DIR.mkdir(parents=True, exist_ok=True)
        lock_path = LISTINGS_DATA_DIR / ".decision.lock"
        with open(lock_path, mode="a+", encoding="utf-8") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def area_covers(areas_text: str, prop_area: str) -> bool:
    """Return True if semicolon-separated areas_text covers prop_area (matches agent.agents_for_area)."""
    target = str(prop_area or "").strip().lower()
    if not target:
        return False
    areas = [x.strip().lower() for x in str(areas_text or "").split(";") if x.strip()]
    return any(target == x or target in x or x in target for x in areas)


def _atomic_write_csv(path: Path, fieldnames: List[str], rows: List[Dict[str, Any]]) -> None:
    """Write a CSV file atomically using a temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r.get(k, "") for k in fieldnames})
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _read_csv_rows(path: Path) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    with open(path, mode="r", encoding="utf-8") as f:
        return [dict(r) for r in csv.DictReader(f)]


def _sanitize_listing_id(listing_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]", "", str(listing_id or "").strip())
    return clean


def _generate_listing_id(existing_ids: set[str]) -> str:
    for _ in range(100):
        code = "".join(secrets.choice(LISTING_ID_ALPHABET) for _ in range(6))
        candidate = f"LST-{code}"
        if candidate not in existing_ids:
            return candidate
    raise RuntimeError("Could not generate a unique listing ID.")


def _parse_int_field(value: Any, label: str) -> Tuple[Optional[int], Optional[str]]:
    raw = str(value if value is not None else "").replace(",", "").strip()
    if not raw:
        return None, f"{label} is required."
    try:
        num = int(raw)
    except ValueError:
        return None, f"{label} must be a whole number."
    return num, None


def _extract_photo_name_and_bytes(item: Any, index: int) -> Tuple[str, bytes]:
    if isinstance(item, dict):
        name = str(item.get("name", f"upload_{index}"))
        raw = item.get("data", b"")
    elif isinstance(item, tuple) and len(item) == 2:
        name = str(item[0])
        raw = item[1]
    else:
        name = str(getattr(item, "name", f"upload_{index}"))
        if hasattr(item, "getvalue"):
            raw = item.getvalue()
        elif hasattr(item, "read"):
            raw = item.read()
        else:
            raw = b""
    if isinstance(raw, bytearray):
        raw = bytes(raw)
    if not isinstance(raw, bytes):
        raw = b""
    return name, raw


def _prepare_clean_image_variants(
    photo_items: Iterable[Any],
    start_index: int = 1,
    min_photos: int = MIN_PHOTOS,
    max_photos: int = MAX_PHOTOS,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """
    Validate JPG/PNG photos (<= 5 MB each), verify real image payload, apply EXIF orientation,
    strip all metadata, and return resized 1600px full + 800px thumbnail PNG/JPEG byte payloads.
    """
    items = list(photo_items or [])
    if len(items) < min_photos:
        return None, f"Please upload at least {min_photos} property photo."
    if len(items) > max_photos:
        return None, f"You can upload at most {max_photos} photos."

    prepared: List[Dict[str, Any]] = []
    for offset, item in enumerate(items):
        idx = start_index + offset
        display_num = offset + 1
        orig_name, raw_bytes = _extract_photo_name_and_bytes(item, idx)
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            return None, f"Photo {display_num} must be a JPG or PNG image."
        if len(raw_bytes) == 0:
            return None, f"Photo {display_num} is empty."
        if len(raw_bytes) > MAX_PHOTO_BYTES:
            return None, f"Photo {display_num} exceeds the 5 MB size limit."

        try:
            with Image.open(io.BytesIO(raw_bytes)) as probe:
                fmt = (probe.format or "").upper()
                if fmt not in ALLOWED_PIL_FORMATS:
                    return None, f"Photo {display_num} is not a valid JPG or PNG image."
                probe.verify()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return None, f"Photo {display_num} could not be verified as a valid image."

        try:
            with Image.open(io.BytesIO(raw_bytes)) as src:
                fmt = (src.format or "").upper()
                oriented = ImageOps.exif_transpose(src)

                if fmt == "PNG" and oriented.mode in ("RGBA", "LA", "P"):
                    rgba = oriented.convert("RGBA")
                    clean_base = Image.new("RGBA", rgba.size)
                    clean_base.putdata(list(rgba.getdata()))
                    out_ext = "png"
                    pil_format = "PNG"
                else:
                    rgb = oriented.convert("RGB")
                    clean_base = Image.new("RGB", rgb.size)
                    clean_base.putdata(list(rgb.getdata()))
                    out_ext = "jpg" if fmt == "JPEG" else "png"
                    pil_format = "JPEG" if out_ext == "jpg" else "PNG"

                full_img = clean_base.copy()
                full_img.thumbnail((FULL_MAX_EDGE, FULL_MAX_EDGE), Image.Resampling.LANCZOS)
                full_buf = io.BytesIO()
                if pil_format == "JPEG":
                    full_img.save(full_buf, format="JPEG", quality=82, optimize=True)
                else:
                    full_img.save(full_buf, format="PNG", optimize=True)

                thumb_img = clean_base.copy()
                thumb_img.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE), Image.Resampling.LANCZOS)
                thumb_buf = io.BytesIO()
                if pil_format == "JPEG":
                    thumb_img.save(thumb_buf, format="JPEG", quality=80, optimize=True)
                else:
                    thumb_img.save(thumb_buf, format="PNG", optimize=True)

                prepared.append({
                    "full_name": f"photo_{idx}.{out_ext}",
                    "thumb_name": f"thumb_{idx}.{out_ext}",
                    "full_bytes": full_buf.getvalue(),
                    "thumb_bytes": thumb_buf.getvalue(),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                })
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return None, f"Photo {idx} could not be processed safely."

    return prepared, None


def _validate_core_property_fields(
    listing: str,
    prop_type: str,
    area: str,
    price_pkr: Any,
    size_sqft: Any,
    bedrooms: Any,
    bathrooms: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate core property specs shared by owner submissions and direct agent additions."""
    clean_listing = str(listing or "").strip().lower()
    if clean_listing not in ALLOWED_LISTINGS:
        return None, "Listing type must be 'rent' or 'sale'."

    clean_type = str(prop_type or "").strip().lower()
    if clean_type not in ALLOWED_TYPES:
        return None, "Property type must be 'flat', 'house', 'portion', or 'plot'."

    clean_area = str(area or "").strip()
    if len(clean_area) < 2:
        return None, "Area is required."

    if isinstance(price_pkr, bool):
        return None, "Price (PKR) must be a whole number."
    price_val, err = _parse_int_field(price_pkr, "Price (PKR)")
    if err or price_val is None or price_val <= 0:
        return None, err or "Price (PKR) must be greater than 0."

    if isinstance(size_sqft, bool):
        return None, "Size (sq ft) must be a whole number."
    size_val, err = _parse_int_field(size_sqft, "Size (sq ft)")
    if err or size_val is None or size_val <= 0:
        return None, err or "Size (sq ft) must be greater than 0."

    if isinstance(bedrooms, bool):
        return None, "Bedrooms must be a whole number."
    bed_val, err = _parse_int_field(bedrooms, "Bedrooms")
    if err or bed_val is None or bed_val < 0:
        return None, err or "Bedrooms must be 0 or more."

    if isinstance(bathrooms, bool):
        return None, "Bathrooms must be a whole number."
    bath_val, err = _parse_int_field(bathrooms, "Bathrooms")
    if err or bath_val is None:
        return None, err or "Bathrooms must be a whole number."
    if clean_type == "plot":
        if bath_val < 0:
            return None, "Bathrooms must be 0 or more for a plot."
    elif bath_val < 1:
        return None, "Bathrooms must be at least 1 (0 is allowed only for plots)."

    return {
        "listing": clean_listing,
        "type": clean_type,
        "area": clean_area,
        "price_pkr": price_val,
        "size_sqft": size_val,
        "bedrooms": bed_val,
        "bathrooms": bath_val,
    }, None


def validate_listing_payload(
    listing: str,
    prop_type: str,
    area: str,
    price_pkr: Any,
    size_sqft: Any,
    bedrooms: Any,
    bathrooms: Any,
    owner_name: str,
    owner_phone: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate non-photo owner listing fields and normalize values."""
    core_fields, core_err = _validate_core_property_fields(
        listing=listing,
        prop_type=prop_type,
        area=area,
        price_pkr=price_pkr,
        size_sqft=size_sqft,
        bedrooms=bedrooms,
        bathrooms=bathrooms,
    )
    if core_err or core_fields is None:
        return None, core_err or "Invalid listing details."

    clean_owner = " ".join(str(owner_name or "").strip().split())
    if len(clean_owner) < 2 or not any(ch.isalpha() for ch in clean_owner):
        return None, "Owner name is required."

    clean_phone = re.sub(r"\s+", " ", str(owner_phone or "").strip())
    digits_only = re.sub(r"\D", "", clean_phone)
    if len(digits_only) < 7 or len(digits_only) > 15:
        return None, "A valid owner phone number (7-15 digits) is required."

    return {
        **core_fields,
        "owner_name": clean_owner,
        "owner_phone": clean_phone,
    }, None


def submit_listing(
    listing: str,
    prop_type: str,
    area: str,
    price_pkr: Any,
    size_sqft: Any,
    bedrooms: Any,
    bathrooms: Any,
    owner_name: str,
    owner_phone: str,
    photos: Iterable[Any],
    submit_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validate and save a new pending property listing plus stripped/resized photos.
    Owner name and phone are stored separately in listing_owners.csv.
    Uses durable.run_once to prevent double submissions.
    """
    clean_fields, field_err = validate_listing_payload(
        listing=listing,
        prop_type=prop_type,
        area=area,
        price_pkr=price_pkr,
        size_sqft=size_sqft,
        bedrooms=bedrooms,
        bathrooms=bathrooms,
        owner_name=owner_name,
        owner_phone=owner_phone,
    )
    if field_err or clean_fields is None:
        return {"status": "error", "message": field_err or "Invalid listing details."}

    if not agent.agents_for_area(clean_fields["area"]):
        return {
            "status": "error",
            "code": "no_active_agent",
            "message": "We do not have an active agent covering this area right now.",
        }

    prepared_photos, photo_err = _prepare_clean_image_variants(photos)
    if photo_err or not prepared_photos:
        return {"status": "error", "message": photo_err or "Invalid photos."}

    if submit_token and str(submit_token).strip():
        once_key = f"listing_submit:{str(submit_token).strip()}"
    else:
        fp_src = "|".join([
            clean_fields["listing"],
            clean_fields["type"],
            clean_fields["area"].lower(),
            str(clean_fields["price_pkr"]),
            str(clean_fields["size_sqft"]),
            str(clean_fields["bedrooms"]),
            str(clean_fields["bathrooms"]),
            clean_fields["owner_name"].lower(),
            clean_fields["owner_phone"],
            ",".join(p["sha256"] for p in prepared_photos),
        ])
        once_key = f"listing_submit:{hashlib.sha256(fp_src.encode('utf-8')).hexdigest()}"

    def _do_submit() -> Dict[str, Any]:
        pending_rows = _read_csv_rows(PENDING_LISTINGS_CSV)
        owner_rows = _read_csv_rows(LISTING_OWNERS_CSV)
        existing_ids = {
            str(r.get("listing_id", "")).strip()
            for r in pending_rows
            if str(r.get("listing_id", "")).strip()
        }
        listing_id = _generate_listing_id(existing_ids)

        target_dir = UPLOADS_DIR / listing_id
        target_dir.mkdir(parents=True, exist_ok=True)
        saved_names: List[str] = []
        for p in prepared_photos:
            (target_dir / p["full_name"]).write_bytes(p["full_bytes"])
            (target_dir / p["thumb_name"]).write_bytes(p["thumb_bytes"])
            saved_names.append(p["full_name"])

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pending_row = {
            "listing_id": listing_id,
            "listing": clean_fields["listing"],
            "type": clean_fields["type"],
            "area": clean_fields["area"],
            "price_pkr": str(clean_fields["price_pkr"]),
            "size_sqft": str(clean_fields["size_sqft"]),
            "bedrooms": str(clean_fields["bedrooms"]),
            "bathrooms": str(clean_fields["bathrooms"]),
            "photo_files": ";".join(saved_names),
            "status": "pending",
            "created_at": now_str,
            "reviewed_at": "",
            "approved_property_id": "",
        }
        owner_row = {
            "listing_id": listing_id,
            "owner_name": clean_fields["owner_name"],
            "owner_phone": clean_fields["owner_phone"],
        }

        pending_rows.append(pending_row)
        owner_rows.append(owner_row)
        _atomic_write_csv(PENDING_LISTINGS_CSV, PENDING_FIELDNAMES, pending_rows)
        _atomic_write_csv(LISTING_OWNERS_CSV, OWNER_FIELDNAMES, owner_rows)

        return {
            "status": "success",
            "listing_id": listing_id,
            "photo_count": len(saved_names),
            "message": f"Listing {listing_id} submitted for review.",
        }

    return durable.run_once(once_key, _do_submit, ttl_seconds=600)


def load_pending_listings(
    status: Optional[str] = None,
    include_owner: bool = False,
) -> List[Dict[str, Any]]:
    """
    Read pending_listings.csv. Owner PII from listing_owners.csv is joined ONLY when
    include_owner=True (intended strictly for the Super Admin review panel).
    """
    rows = _read_csv_rows(PENDING_LISTINGS_CSV)
    owners_by_id: Dict[str, Dict[str, str]] = {}
    if include_owner:
        for o in _read_csv_rows(LISTING_OWNERS_CSV):
            lid = str(o.get("listing_id", "")).strip()
            if lid:
                owners_by_id[lid] = o

    want_status = str(status or "").strip().lower()
    result: List[Dict[str, Any]] = []
    for r in rows:
        row_status = str(r.get("status", "")).strip().lower()
        if want_status and row_status != want_status:
            continue
        item: Dict[str, Any] = dict(r)
        lid = str(r.get("listing_id", "")).strip()
        if include_owner:
            owner = owners_by_id.get(lid, {})
            item["owner_name"] = owner.get("owner_name", "")
            item["owner_phone"] = owner.get("owner_phone", "")
        result.append(item)
    return result


def load_pending_listings_for_areas(
    areas_text: str,
    status: Optional[str] = "pending",
    include_owner: bool = True,
) -> List[Dict[str, Any]]:
    """
    Filter pending listings by areas_text FIRST, then attach owner details ONLY for those matched IDs.
    """
    rows = _read_csv_rows(PENDING_LISTINGS_CSV)
    want_status = str(status or "").strip().lower()
    filtered_rows: List[Dict[str, str]] = []
    matched_ids: set[str] = set()

    for r in rows:
        row_status = str(r.get("status", "")).strip().lower()
        if want_status and row_status != want_status:
            continue
        if not area_covers(areas_text, r.get("area", "")):
            continue
        lid = str(r.get("listing_id", "")).strip()
        if lid:
            matched_ids.add(lid)
        filtered_rows.append(r)

    owners_by_id: Dict[str, Dict[str, str]] = {}
    if include_owner and matched_ids:
        for o in _read_csv_rows(LISTING_OWNERS_CSV):
            lid = str(o.get("listing_id", "")).strip()
            if lid in matched_ids:
                owners_by_id[lid] = o

    result: List[Dict[str, Any]] = []
    for r in filtered_rows:
        item: Dict[str, Any] = dict(r)
        if include_owner:
            lid = str(r.get("listing_id", "")).strip()
            owner = owners_by_id.get(lid, {})
            item["owner_name"] = owner.get("owner_name", "")
            item["owner_phone"] = owner.get("owner_phone", "")
        result.append(item)
    return result


def find_orphaned_pending_listings(removed_agent_areas: str) -> List[Dict[str, Any]]:
    """
    Return pending listings in removed_agent_areas that now have no active covering agent.
    Read-only: never modifies, approves, or rejects any listing.
    """
    pending = load_pending_listings(status="pending", include_owner=False)
    orphaned: List[Dict[str, Any]] = []
    for item in pending:
        prop_area = str(item.get("area", "")).strip()
        if area_covers(removed_agent_areas, prop_area) and not agent.agents_for_area(prop_area):
            orphaned.append(item)
    return orphaned


def _next_property_id(properties: List[Dict[str, Any]]) -> str:
    numeric_ids = [
        int(str(p.get("property_id", "")).strip())
        for p in properties
        if str(p.get("property_id", "")).strip().isdigit()
    ]
    existing_all = {str(p.get("property_id", "")).strip() for p in properties}
    candidate = max(numeric_ids, default=100) + 1
    while str(candidate) in existing_all:
        candidate += 1
    return str(candidate)


def approve_listing(listing_id: str, allowed_areas: Optional[str] = None) -> Dict[str, Any]:
    """
    Approve a pending listing and append it to properties.csv with a unique property_id.
    Owner contact info is never copied to properties.csv. Re-checks pending status and optional
    allowed_areas inside a lock so an approved/rejected listing cannot flip across sessions.
    """
    clean_id = _sanitize_listing_id(listing_id)
    if not clean_id:
        return {"status": "error", "message": "Invalid listing ID."}

    with _locked_decision_section():
        rows = _read_csv_rows(PENDING_LISTINGS_CSV)
        target_pre = next((r for r in rows if str(r.get("listing_id", "")).strip() == clean_id), None)
        if target_pre is None:
            return {"status": "error", "message": f"Listing '{clean_id}' not found."}
        if allowed_areas is not None and not area_covers(allowed_areas, target_pre.get("area", "")):
            return {"status": "error", "message": "This listing is no longer in your assigned areas."}
        pre_status = str(target_pre.get("status", "")).strip().lower()
        if pre_status == "rejected":
            return {"status": "error", "message": f"Listing '{clean_id}' is already rejected and cannot be approved."}

        def _do_approve() -> Dict[str, Any]:
            fresh_rows = _read_csv_rows(PENDING_LISTINGS_CSV)
            target = next((r for r in fresh_rows if str(r.get("listing_id", "")).strip() == clean_id), None)
            if target is None:
                return {"status": "error", "message": f"Listing '{clean_id}' not found."}
            if allowed_areas is not None and not area_covers(allowed_areas, target.get("area", "")):
                return {"status": "error", "message": "This listing is no longer in your assigned areas."}
            if str(target.get("status", "")).strip().lower() != "pending":
                return {"status": "error", "message": f"Listing '{clean_id}' is already {target.get('status')}."}

            props = agent.load_properties()
            new_pid = _next_property_id(props)
            props.append({
                "property_id": new_pid,
                "area": str(target.get("area", "")).strip(),
                "type": str(target.get("type", "")).strip().lower(),
                "listing": str(target.get("listing", "")).strip().lower(),
                "bedrooms": int(target["bedrooms"]) if str(target.get("bedrooms", "")).strip().isdigit() else target.get("bedrooms", 0),
                "price_pkr": int(target["price_pkr"]) if str(target.get("price_pkr", "")).strip().isdigit() else target.get("price_pkr", 0),
                "status": "available",
                "listing_url": "",
                "size_sqft": int(target["size_sqft"]) if str(target.get("size_sqft", "")).strip().isdigit() else target.get("size_sqft", ""),
                "bathrooms": int(target["bathrooms"]) if str(target.get("bathrooms", "")).strip().isdigit() else target.get("bathrooms", ""),
                "listing_id": clean_id,
            })
            agent.save_properties(props)

            target["status"] = "approved"
            target["reviewed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            target["approved_property_id"] = new_pid
            _atomic_write_csv(PENDING_LISTINGS_CSV, PENDING_FIELDNAMES, fresh_rows)

            return {
                "status": "success",
                "listing_id": clean_id,
                "property_id": new_pid,
                "message": f"Listing {clean_id} approved as Property {new_pid}.",
            }

        return durable.run_once(f"listing_approve:{clean_id}", _do_approve, ttl_seconds=86400)


def reject_listing(listing_id: str, allowed_areas: Optional[str] = None) -> Dict[str, Any]:
    """
    Reject a pending listing without adding it to properties.csv.
    Re-checks pending status and optional allowed_areas inside a shared lock.
    """
    clean_id = _sanitize_listing_id(listing_id)
    if not clean_id:
        return {"status": "error", "message": "Invalid listing ID."}

    with _locked_decision_section():
        rows = _read_csv_rows(PENDING_LISTINGS_CSV)
        target_pre = next((r for r in rows if str(r.get("listing_id", "")).strip() == clean_id), None)
        if target_pre is None:
            return {"status": "error", "message": f"Listing '{clean_id}' not found."}
        if allowed_areas is not None and not area_covers(allowed_areas, target_pre.get("area", "")):
            return {"status": "error", "message": "This listing is no longer in your assigned areas."}
        pre_status = str(target_pre.get("status", "")).strip().lower()
        if pre_status == "approved":
            return {"status": "error", "message": f"Listing '{clean_id}' is already approved and cannot be rejected."}

        def _do_reject() -> Dict[str, Any]:
            fresh_rows = _read_csv_rows(PENDING_LISTINGS_CSV)
            target = next((r for r in fresh_rows if str(r.get("listing_id", "")).strip() == clean_id), None)
            if target is None:
                return {"status": "error", "message": f"Listing '{clean_id}' not found."}
            if allowed_areas is not None and not area_covers(allowed_areas, target.get("area", "")):
                return {"status": "error", "message": "This listing is no longer in your assigned areas."}
            if str(target.get("status", "")).strip().lower() != "pending":
                return {"status": "error", "message": f"Listing '{clean_id}' is already {target.get('status')}."}

            target["status"] = "rejected"
            target["reviewed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _atomic_write_csv(PENDING_LISTINGS_CSV, PENDING_FIELDNAMES, fresh_rows)

            return {
                "status": "success",
                "listing_id": clean_id,
                "message": f"Listing {clean_id} rejected.",
            }

        return durable.run_once(f"listing_reject:{clean_id}", _do_reject, ttl_seconds=86400)


def _ordered_photo_names(listing_id: str) -> List[str]:
    clean_id = _sanitize_listing_id(listing_id)
    if not clean_id:
        return []
    for r in _read_csv_rows(PENDING_LISTINGS_CSV):
        if str(r.get("listing_id", "")).strip() == clean_id:
            raw = str(r.get("photo_files", "") or "")
            names = [Path(x.strip()).name for x in raw.split(";") if x.strip()]
            if names:
                return names
    folder = UPLOADS_DIR / clean_id
    if not folder.is_dir():
        return []
    return sorted(
        p.name for p in folder.iterdir()
        if p.is_file() and p.name.startswith("photo_") and p.suffix.lower() in ALLOWED_EXTENSIONS
    )


def get_listing_card_thumb(listing_id: str) -> Optional[str]:
    """Return path to the 800px card thumbnail if it exists on disk, else None."""
    clean_id = _sanitize_listing_id(listing_id)
    if not clean_id:
        return None
    folder = UPLOADS_DIR / clean_id
    if not folder.is_dir():
        return None

    for full_name in _ordered_photo_names(clean_id):
        safe_name = Path(full_name).name
        thumb_name = (
            f"thumb_{safe_name[len('photo_'):]}"
            if safe_name.startswith("photo_")
            else f"thumb_{safe_name}"
        )
        thumb_path = folder / thumb_name
        if thumb_path.is_file():
            return str(thumb_path)
        full_path = folder / safe_name
        if full_path.is_file():
            return str(full_path)

    for p in sorted(folder.iterdir()):
        if p.is_file() and p.name.startswith("thumb_") and p.suffix.lower() in ALLOWED_EXTENSIONS:
            return str(p)
    return None


def get_listing_gallery_photos(listing_id: str) -> List[str]:
    """Return paths to existing full-resolution gallery photos for a listing (missing-safe)."""
    clean_id = _sanitize_listing_id(listing_id)
    if not clean_id:
        return []
    folder = UPLOADS_DIR / clean_id
    if not folder.is_dir():
        return []

    paths: List[str] = []
    for name in _ordered_photo_names(clean_id):
        candidate = folder / Path(name).name
        if candidate.is_file():
            paths.append(str(candidate))
    return paths


def _resolve_photo_folder_id(prop: Dict[str, Any]) -> str:
    """Return the uploads subfolder identifier for an approved owner listing or seed property."""
    lid = _sanitize_listing_id(str(prop.get("listing_id", "") or ""))
    pid = _sanitize_listing_id(str(prop.get("property_id", "") or ""))
    if lid:
        return lid
    return pid


def _thumb_filename_for(full_name: str) -> str:
    safe_name = Path(full_name).name
    if safe_name.startswith("photo_"):
        return f"thumb_{safe_name[len('photo_'):]}"
    return f"thumb_{safe_name}"


def list_property_photo_entries(prop: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    Return existing photo metadata dicts ({filename, full_path, thumb_path, folder_id})
    for either an approved owner listing (uploads/<listing_id>/) or an old property (uploads/<property_id>/).
    """
    folder_id = _resolve_photo_folder_id(prop)
    if not folder_id:
        return []
    folder = UPLOADS_DIR / folder_id
    if not folder.is_dir():
        return []

    entries: List[Dict[str, str]] = []
    for name in _ordered_photo_names(folder_id):
        safe_name = Path(name).name
        full_path = folder / safe_name
        thumb_path = folder / _thumb_filename_for(safe_name)
        has_full = full_path.is_file()
        has_thumb = thumb_path.is_file()
        if not has_full and not has_thumb:
            continue
        entries.append({
            "filename": safe_name,
            "full_path": str(full_path if has_full else thumb_path),
            "thumb_path": str(thumb_path if has_thumb else full_path),
            "folder_id": folder_id,
        })
    return entries


def _append_property_edit_log(
    agent_name: str,
    property_id: str,
    area: str,
    changes: Dict[str, str],
) -> None:
    """Append an audit line recording who edited which property fields/photos and when (no PII)."""
    PROPERTY_EDITS_LOG.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    detail = "; ".join(f"{k}={v}" for k, v in changes.items()) if changes else "no_field_changes"
    line = f"{ts} | agent={agent_name} | property_id={property_id} | area={area} | {detail}\n"
    with open(PROPERTY_EDITS_LOG, mode="a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def validate_zameen_url(url: Any) -> Tuple[str, Optional[str]]:
    """
    Validate an optional Zameen.com URL.
    Blank values return ('', None) so agents can clear an existing link.
    Non-blank values must be https:// links on zameen.com or a subdomain.
    """
    raw = str(url if url is not None else "").strip()
    if not raw:
        return "", None
    if any(ch.isspace() for ch in raw):
        return "", "Zameen.com URL must be a valid https link on zameen.com (no spaces)."
    try:
        parsed = urlparse(raw)
    except Exception:
        return "", "Zameen.com URL must be a valid https link on zameen.com (or leave blank)."
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme.lower() == "https" and (host == "zameen.com" or host.endswith(".zameen.com")):
        return raw, None
    return "", "Zameen.com URL must be an https link on zameen.com (or leave blank)."


def find_upcoming_viewings_for_property(property_id: str) -> List[Dict[str, str]]:
    """Return future booked viewings for property_id sorted chronologically (never modifies slots)."""
    clean_pid = str(property_id or "").strip()
    if not clean_pid:
        return []
    now = datetime.now()
    items: List[Tuple[datetime, Dict[str, str]]] = []
    for s in agent.load_slots():
        if str(s.get("property_id", "")).strip() != clean_pid:
            continue
        if str(s.get("status", "")).strip().lower() != "booked":
            continue
        d_str = str(s.get("date", "")).strip()
        t_str = str(s.get("time", "")).strip()
        try:
            dt = datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if dt > now:
            items.append((
                dt,
                {
                    "customer_name": str(s.get("customer_name", "")).strip(),
                    "viewing_time": agent.format_viewing_time(dt),
                    "agent_name": str(s.get("agent_name", "")).strip(),
                    "date": d_str,
                    "time": t_str,
                },
            ))
    items.sort(key=lambda pair: pair[0])
    return [row for _, row in items]


def update_property_by_agent(
    agent_name: str,
    property_id: str,
    price_pkr: Any,
    bedrooms: Any,
    bathrooms: Any = "",
    size_sqft: Any = "",
    new_photos: Optional[Iterable[Any]] = None,
    remove_photo_names: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    listing_url: Optional[str] = None,
    confirm_booked_with_viewings: bool = False,
) -> Dict[str, Any]:
    """
    Validate and save agent edits to a property in their assigned areas (price, bedrooms,
    optional bathrooms/size_sqft, and safe add/remove photos). Re-checks agent active status
    and area permission inside a lock, preserves all other CSV columns/rows, and logs edits.
    """
    clean_agent = str(agent_name or "").strip()
    clean_pid = str(property_id or "").strip()
    if not clean_agent:
        return {"status": "error", "message": "Agent identity is required."}
    if not clean_pid:
        return {"status": "error", "message": "Property ID is required."}

    with _locked_decision_section():
        agents = agent.load_agents()
        agent_row = next(
            (a for a in agents if str(a.get("agent_name", "")).strip().lower() == clean_agent.lower()),
            None,
        )
        if agent_row is None or not agent.is_agent_active(agent_row):
            return {"status": "error", "message": "Only active agents can edit properties."}

        props = agent.load_properties()
        target = next((p for p in props if str(p.get("property_id", "")).strip() == clean_pid), None)
        if target is None:
            return {"status": "error", "message": f"Property '{clean_pid}' not found."}

        if not area_covers(agent_row.get("areas", ""), target.get("area", "")):
            return {
                "status": "error",
                "message": "You do not have permission to edit properties outside your assigned areas.",
            }

        clean_type = str(target.get("type", "")).strip().lower()

        if isinstance(price_pkr, bool):
            return {"status": "error", "message": "Price (PKR) must be a whole number."}
        price_val, err = _parse_int_field(price_pkr, "Price (PKR)")
        if err or price_val is None or price_val <= 0:
            return {"status": "error", "message": err or "Price (PKR) must be greater than 0."}

        if isinstance(bedrooms, bool):
            return {"status": "error", "message": "Bedrooms must be a whole number."}
        bed_val, err = _parse_int_field(bedrooms, "Bedrooms")
        if err or bed_val is None:
            return {"status": "error", "message": err or "Bedrooms must be a whole number."}
        if clean_type == "plot":
            if bed_val < 0:
                return {"status": "error", "message": "Bedrooms must be 0 or more for a plot."}
        elif bed_val < 1:
            return {"status": "error", "message": "Bedrooms must be at least 1 (0 is allowed only for plots)."}

        orig_bath_raw = str(target.get("bathrooms", "") if target.get("bathrooms", "") is not None else "").strip()
        bath_raw = "" if bathrooms is None else str(bathrooms).replace(",", "").strip()
        if isinstance(bathrooms, bool):
            return {"status": "error", "message": "Bathrooms must be a whole number."}
        bath_val: Any
        if bath_raw == "":
            if orig_bath_raw == "":
                bath_val = ""
            else:
                return {"status": "error", "message": "Bathrooms cannot be cleared once set."}
        else:
            parsed_bath, err = _parse_int_field(bath_raw, "Bathrooms")
            if err or parsed_bath is None:
                return {"status": "error", "message": err or "Bathrooms must be a whole number."}
            if clean_type == "plot":
                if parsed_bath < 0:
                    return {"status": "error", "message": "Bathrooms must be 0 or more for a plot."}
            elif parsed_bath < 1:
                return {"status": "error", "message": "Bathrooms must be at least 1 (0 is allowed only for plots)."}
            bath_val = parsed_bath

        orig_size_raw = str(target.get("size_sqft", "") if target.get("size_sqft", "") is not None else "").strip()
        size_raw = "" if size_sqft is None else str(size_sqft).replace(",", "").strip()
        if isinstance(size_sqft, bool):
            return {"status": "error", "message": "Size (sq ft) must be a whole number."}
        size_val: Any
        if size_raw == "":
            if orig_size_raw == "":
                size_val = ""
            else:
                return {"status": "error", "message": "Size (sq ft) cannot be cleared once set."}
        else:
            parsed_size, err = _parse_int_field(size_raw, "Size (sq ft)")
            if err or parsed_size is None or parsed_size <= 0:
                return {"status": "error", "message": err or "Size (sq ft) must be greater than 0."}
            size_val = parsed_size

        old_status = str(target.get("status", "available") or "available").strip().lower()
        if status is not None:
            new_status = str(status).strip().lower()
            if new_status not in ALLOWED_PROPERTY_STATUSES:
                return {"status": "error", "message": "Status must be 'available' or 'booked'."}
        else:
            new_status = old_status

        old_url = str(target.get("listing_url", "") or "").strip()
        if listing_url is not None:
            new_url, url_err = validate_zameen_url(listing_url)
            if url_err:
                return {"status": "error", "message": url_err}
        else:
            new_url = old_url

        folder_id = _resolve_photo_folder_id(target)
        target_dir = UPLOADS_DIR / folder_id if folder_id else None
        existing_entries = list_property_photo_entries(target)
        existing_names = [e["filename"] for e in existing_entries]
        remove_set = {Path(str(n).strip()).name for n in (remove_photo_names or []) if str(n).strip()}
        removed_names = [n for n in existing_names if n in remove_set]
        remaining_names = [n for n in existing_names if n not in remove_set]

        incoming_photos = list(new_photos or [])
        if len(remaining_names) + len(incoming_photos) > MAX_PHOTOS:
            return {
                "status": "error",
                "message": (
                    f"A property can have at most {MAX_PHOTOS} photos "
                    f"(keeping {len(remaining_names)}, adding {len(incoming_photos)})."
                ),
            }

        max_idx = 0
        for fname in existing_names:
            m = re.match(r"^(?:photo|thumb)_(\d+)\.", fname)
            if m:
                max_idx = max(max_idx, int(m.group(1)))
        if target_dir is not None and target_dir.is_dir():
            for disk_file in target_dir.iterdir():
                m = re.match(r"^(?:photo|thumb)_(\d+)\.", disk_file.name)
                if m:
                    max_idx = max(max_idx, int(m.group(1)))

        prepared_new: List[Dict[str, Any]] = []
        if incoming_photos:
            prepared_new, photo_err = _prepare_clean_image_variants(
                incoming_photos,
                start_index=max_idx + 1,
                min_photos=0,
                max_photos=MAX_PHOTOS - len(remaining_names),
            )
            if photo_err or prepared_new is None:
                return {"status": "error", "message": photo_err or "Invalid photos."}

        if new_status == "booked" and old_status != "booked" and not confirm_booked_with_viewings:
            upcoming_viewings = find_upcoming_viewings_for_property(clean_pid)
            if upcoming_viewings:
                return {
                    "status": "confirm_needed",
                    "property_id": clean_pid,
                    "upcoming_viewings": upcoming_viewings,
                    "message": (
                        f"Property #{clean_pid} has {len(upcoming_viewings)} upcoming viewing(s). "
                        "Please confirm marking it as booked (existing viewings will not be cancelled)."
                    ),
                }

        if target_dir is not None:
            if prepared_new:
                target_dir.mkdir(parents=True, exist_ok=True)
                for p_item in prepared_new:
                    (target_dir / p_item["full_name"]).write_bytes(p_item["full_bytes"])
                    (target_dir / p_item["thumb_name"]).write_bytes(p_item["thumb_bytes"])
            if removed_names and target_dir.is_dir():
                for rem_name in removed_names:
                    (target_dir / rem_name).unlink(missing_ok=True)
                    (target_dir / _thumb_filename_for(rem_name)).unlink(missing_ok=True)

        final_names = remaining_names + [p_item["full_name"] for p_item in prepared_new]
        lid = _sanitize_listing_id(str(target.get("listing_id", "") or ""))
        if lid and (removed_names or prepared_new) and PENDING_LISTINGS_CSV.exists():
            pending_rows = _read_csv_rows(PENDING_LISTINGS_CSV)
            pending_changed = False
            for r in pending_rows:
                if str(r.get("listing_id", "")).strip() == lid:
                    r["photo_files"] = ";".join(final_names)
                    pending_changed = True
                    break
            if pending_changed:
                _atomic_write_csv(PENDING_LISTINGS_CSV, PENDING_FIELDNAMES, pending_rows)

        changes: Dict[str, str] = {}
        old_price = str(target.get("price_pkr", "")).strip()
        old_bed = str(target.get("bedrooms", "")).strip()
        if old_price != str(price_val):
            changes["price_pkr"] = f"{old_price}->{price_val}"
        if old_bed != str(bed_val):
            changes["bedrooms"] = f"{old_bed}->{bed_val}"
        if orig_bath_raw != str(bath_val):
            changes["bathrooms"] = f"{orig_bath_raw or 'blank'}->{bath_val if bath_val != '' else 'blank'}"
        if orig_size_raw != str(size_val):
            changes["size_sqft"] = f"{orig_size_raw or 'blank'}->{size_val if size_val != '' else 'blank'}"
        if old_status != new_status:
            changes["status"] = f"{old_status}->{new_status}"
        if old_url != new_url:
            changes["listing_url"] = (new_url if new_url else "cleared")
        if prepared_new:
            changes["photos_added"] = str(len(prepared_new))
        if removed_names:
            changes["photos_removed"] = str(len(removed_names))
        if prepared_new or removed_names:
            changes["photos_total"] = str(len(final_names))

        target["price_pkr"] = price_val
        target["bedrooms"] = bed_val
        target["bathrooms"] = bath_val
        target["size_sqft"] = size_val
        target["status"] = new_status
        target["listing_url"] = new_url
        agent.save_properties(props)

        _append_property_edit_log(
            agent_name=str(agent_row.get("agent_name", clean_agent)),
            property_id=clean_pid,
            area=str(target.get("area", "")),
            changes=changes,
        )

        return {
            "status": "success",
            "property_id": clean_pid,
            "changes": changes,
            "photo_count": len(final_names),
            "message": f"Updated Property #{clean_pid}.",
        }


def add_property_by_agent(
    agent_name: str,
    listing: str,
    prop_type: str,
    area: str,
    price_pkr: Any,
    size_sqft: Any,
    bedrooms: Any,
    bathrooms: Any,
    photos: Optional[Iterable[Any]] = None,
    submit_token: Optional[str] = None,
    listing_url: str = "",
) -> Dict[str, Any]:
    """
    Validate and directly publish a new property added by an active agent for one of their
    assigned areas (no approval queue, no owner PII). Validates permissions, specs, and photos
    BEFORE calling durable.run_once so failed attempts are never cached by double-click guards.
    """
    clean_agent = str(agent_name or "").strip()
    if not clean_agent:
        return {"status": "error", "message": "Agent identity is required."}

    with _locked_decision_section():
        agents = agent.load_agents()
        agent_row = next(
            (a for a in agents if str(a.get("agent_name", "")).strip().lower() == clean_agent.lower()),
            None,
        )
        if agent_row is None or not agent.is_agent_active(agent_row):
            return {"status": "error", "message": "Only active agents can add properties."}

        clean_fields, field_err = _validate_core_property_fields(
            listing=listing,
            prop_type=prop_type,
            area=area,
            price_pkr=price_pkr,
            size_sqft=size_sqft,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
        )
        if field_err or clean_fields is None:
            return {"status": "error", "message": field_err or "Invalid property details."}

        if not area_covers(agent_row.get("areas", ""), clean_fields["area"]):
            return {
                "status": "error",
                "message": "You do not have permission to add properties outside your assigned areas.",
            }

        clean_url, url_err = validate_zameen_url(listing_url)
        if url_err:
            return {"status": "error", "message": url_err}

        photo_items = list(photos or [])
        prepared_photos: List[Dict[str, Any]] = []
        if photo_items:
            prepared_photos, photo_err = _prepare_clean_image_variants(
                photo_items,
                start_index=1,
                min_photos=0,
                max_photos=MAX_PHOTOS,
            )
            if photo_err or prepared_photos is None:
                return {"status": "error", "message": photo_err or "Invalid photos."}

        if submit_token and str(submit_token).strip():
            once_key = f"agent_prop_add:{str(submit_token).strip()}"
        else:
            fp_src = "|".join([
                clean_agent.lower(),
                clean_fields["listing"],
                clean_fields["type"],
                clean_fields["area"].lower(),
                str(clean_fields["price_pkr"]),
                str(clean_fields["size_sqft"]),
                str(clean_fields["bedrooms"]),
                str(clean_fields["bathrooms"]),
                clean_url,
                ",".join(p["sha256"] for p in prepared_photos),
            ])
            once_key = f"agent_prop_add:{hashlib.sha256(fp_src.encode('utf-8')).hexdigest()}"

        def _do_add() -> Dict[str, Any]:
            props = agent.load_properties()
            new_pid = _next_property_id(props)

            if prepared_photos:
                target_dir = UPLOADS_DIR / new_pid
                target_dir.mkdir(parents=True, exist_ok=True)
                for p_item in prepared_photos:
                    (target_dir / p_item["full_name"]).write_bytes(p_item["full_bytes"])
                    (target_dir / p_item["thumb_name"]).write_bytes(p_item["thumb_bytes"])

            props.append({
                "property_id": new_pid,
                "area": clean_fields["area"],
                "type": clean_fields["type"],
                "listing": clean_fields["listing"],
                "bedrooms": clean_fields["bedrooms"],
                "price_pkr": clean_fields["price_pkr"],
                "status": "available",
                "listing_url": clean_url,
                "size_sqft": clean_fields["size_sqft"],
                "bathrooms": clean_fields["bathrooms"],
                "listing_id": "",
            })
            agent.save_properties(props)

            add_log_changes = {
                "action": "added",
                "listing": clean_fields["listing"],
                "type": clean_fields["type"],
                "price_pkr": str(clean_fields["price_pkr"]),
                "size_sqft": str(clean_fields["size_sqft"]),
                "bedrooms": str(clean_fields["bedrooms"]),
                "bathrooms": str(clean_fields["bathrooms"]),
                "photos_added": str(len(prepared_photos)),
            }
            if clean_url:
                add_log_changes["listing_url"] = clean_url
            _append_property_edit_log(
                agent_name=str(agent_row.get("agent_name", clean_agent)),
                property_id=new_pid,
                area=clean_fields["area"],
                changes=add_log_changes,
            )

            return {
                "status": "success",
                "property_id": new_pid,
                "photo_count": len(prepared_photos),
                "message": f"Added Property #{new_pid} ({clean_fields['area']}).",
            }

        return durable.run_once(once_key, _do_add, ttl_seconds=600)
