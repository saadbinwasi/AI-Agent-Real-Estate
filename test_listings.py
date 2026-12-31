"""
test_listings.py - Offline tests for Part 1 owner property listings, EXIF/resize pipeline,
durable idempotency, PII isolation, and backward compatibility with properties.csv.
Runs exclusively on temporary copies/directories; never touches real project data.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List

from PIL import Image

import agent
import brain
import durable
import listings

BASE_DIR = Path(__file__).resolve().parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_real_files() -> Dict[Path, str]:
    files = [
        BASE_DIR / "properties.csv",
        BASE_DIR / "agents.csv",
        BASE_DIR / "agent_slots.csv",
        BASE_DIR / "viewings.csv",
        BASE_DIR / "viewings_log.csv",
        BASE_DIR / "staff_alerts.log",
        BASE_DIR / "guard_log.csv",
        BASE_DIR / "linked_customers.json",
    ]
    return {p: _sha256_file(p) for p in files if p.is_file()}


def _make_jpeg_bytes(width: int, height: int, add_exif: bool = False) -> bytes:
    img = Image.new("RGB", (width, height), color=(15, 42, 74))
    buf = io.BytesIO()
    if add_exif:
        exif = Image.Exif()
        exif[271] = "SecretCameraBrand"  # Make
        exif[272] = "PrivateModelX"      # Model
        exif[274] = 6                    # Orientation rotate
        img.save(buf, format="JPEG", exif=exif.tobytes())
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_png_bytes(width: int, height: int) -> bytes:
    img = Image.new("RGBA", (width, height), color=(176, 141, 87, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main() -> int:
    before_hashes = _snapshot_real_files()
    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" ({detail})" if detail else ""))

    orig_props = agent.PROPERTIES_CSV
    orig_data_dir = listings.LISTINGS_DATA_DIR
    orig_pending = listings.PENDING_LISTINGS_CSV
    orig_owners = listings.LISTING_OWNERS_CSV
    orig_uploads = listings.UPLOADS_DIR
    orig_durable_env = os.environ.get("DURABLE_STATE_DIR")

    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_listings_test_"))
    try:
        shutil.copy2(BASE_DIR / "properties.csv", tmp_dir / "properties.csv")
        agent.PROPERTIES_CSV = tmp_dir / "properties.csv"
        listings.LISTINGS_DATA_DIR = tmp_dir / "listings_data"
        listings.PENDING_LISTINGS_CSV = listings.LISTINGS_DATA_DIR / "pending_listings.csv"
        listings.LISTING_OWNERS_CSV = listings.LISTINGS_DATA_DIR / "listing_owners.csv"
        listings.UPLOADS_DIR = tmp_dir / "uploads"
        os.environ["DURABLE_STATE_DIR"] = str(tmp_dir / "state")

        # 1. Existing properties.csv rows load cleanly with optional columns empty
        old_props = agent.load_properties()
        check(
            "Existing properties.csv backward-compatible in load_properties()",
            len(old_props) >= 10 and all("size_sqft" in p and "bathrooms" in p for p in old_props),
            f"count={len(old_props)}",
        )

        # 2. Bad files (non-image, >5MB, bad photo count) rejected cleanly
        res_txt = listings.submit_listing(
            "sale", "house", "DHA Phase 6", 65000000, 4500, 5, 5,
            "Tariq Mahmood", "03001234567",
            [("../../evil.jpg", b"not actually a jpeg image")],
            submit_token="tok_bad_txt",
        )
        oversized = b"\xff\xd8\xff" + (b"\x00" * (5 * 1024 * 1024 + 50))
        res_big = listings.submit_listing(
            "sale", "house", "DHA Phase 6", 65000000, 4500, 5, 5,
            "Tariq Mahmood", "03001234567",
            [("huge.jpg", oversized)],
            submit_token="tok_bad_big",
        )
        res_zero = listings.submit_listing(
            "sale", "house", "DHA Phase 6", 65000000, 4500, 5, 5,
            "Tariq Mahmood", "03001234567",
            [],
            submit_token="tok_bad_zero",
        )
        res_seven = listings.submit_listing(
            "sale", "house", "DHA Phase 6", 65000000, 4500, 5, 5,
            "Tariq Mahmood", "03001234567",
            [(f"p{i}.png", _make_png_bytes(400, 300)) for i in range(7)],
            submit_token="tok_bad_seven",
        )
        check(
            "Bad/non-image, >5MB, 0-photo, and 7-photo uploads rejected cleanly",
            all(r["status"] == "error" for r in (res_txt, res_big, res_zero, res_seven))
            and not listings.PENDING_LISTINGS_CSV.exists(),
        )

        # 3. bathrooms=0 rejected for flat, allowed for plot
        valid_img = _make_jpeg_bytes(2400, 1600, add_exif=True)
        res_flat_zero = listings.submit_listing(
            "rent", "flat", "Clifton", 180000, 1800, 3, 0,
            "Sana Khan", "03219876543",
            [("living_room.jpg", valid_img)],
            submit_token="tok_flat_zero",
        )
        res_plot_zero = listings.submit_listing(
            "sale", "plot", "DHA Phase 7", 48000000, 4500, 0, 0,
            "Bilal Siddiqui", "03335554444",
            [("../../cam/plot_pic.jpg", valid_img)],
            submit_token="tok_plot_zero",
        )
        check(
            "bathrooms=0 rejected for flat and allowed for plot",
            res_flat_zero["status"] == "error" and res_plot_zero["status"] == "success",
            f"flat={res_flat_zero['status']}, plot={res_plot_zero['status']}",
        )

        # 4. EXIF stripped, resized (<=1600px full, <=800px thumb), server-generated filenames
        plot_lid = res_plot_zero["listing_id"]
        thumb_path = listings.get_listing_card_thumb(plot_lid)
        gallery_paths = listings.get_listing_gallery_photos(plot_lid)
        with Image.open(gallery_paths[0]) as full_im:
            full_size = full_im.size
            full_exif_len = len(full_im.getexif())
            full_info_str = str(full_im.info)
        with Image.open(thumb_path) as thumb_im:
            thumb_size = thumb_im.size
        check(
            "Images resized (<=1600px full, <=800px thumb), EXIF stripped, safe server filenames",
            Path(gallery_paths[0]).name == "photo_1.jpg"
            and Path(thumb_path).name == "thumb_1.jpg"
            and max(full_size) == 1600
            and max(thumb_size) == 800
            and full_exif_len == 0
            and "SecretCameraBrand" not in full_info_str,
            f"full={full_size}, thumb={thumb_size}, exif={full_exif_len}",
        )

        # 5. Double-submit blocked by durable.run_once
        dup_submit = listings.submit_listing(
            "sale", "plot", "DHA Phase 7", 48000000, 4500, 0, 0,
            "Bilal Siddiqui", "03335554444",
            [("plot.jpg", valid_img)],
            submit_token="tok_plot_zero",
        )
        pending_now = listings.load_pending_listings(status="pending")
        check(
            "Double submit with same token blocked via durable.run_once",
            dup_submit["listing_id"] == plot_lid and len(pending_now) == 1,
            f"pending_count={len(pending_now)}",
        )

        # 6. Pending & rejected listings stay hidden from properties.csv & search_properties
        pre_search = agent.search_properties(area="DHA Phase 7", listing="sale")
        res_reject_sub = listings.submit_listing(
            "rent", "house", "Gulshan-e-Iqbal", 210000, 2700, 4, 4,
            "Nadia Qureshi", "03017778899",
            [("house.png", _make_png_bytes(1200, 900))],
            submit_token="tok_reject_1",
        )
        rej_lid = res_reject_sub["listing_id"]
        rej_res = listings.reject_listing(rej_lid)
        post_rej_search = agent.search_properties(area="Gulshan-e-Iqbal", listing="rent")
        check(
            "Pending and rejected listings remain hidden from search_properties()",
            all(str(p.get("listing_id", "")) != plot_lid for p in pre_search["properties"])
            and rej_res["status"] == "success"
            and all(str(p.get("listing_id", "")) != rej_lid for p in post_rej_search["properties"]),
        )

        # 7. Approve once + double-approve blocked + owner PII isolated
        app1 = listings.approve_listing(plot_lid)
        app2 = listings.approve_listing(plot_lid)
        new_pid = app1["property_id"]
        post_app_search = agent.search_properties(property_id=new_pid)
        props_csv_text = agent.PROPERTIES_CSV.read_text(encoding="utf-8")
        public_pending = listings.load_pending_listings(include_owner=False)
        admin_pending = listings.load_pending_listings(include_owner=True)
        matched_prop = post_app_search["properties"][0] if post_app_search["properties"] else {}
        check(
            "Approve adds unique property_id to properties.csv once and keeps owner PII isolated",
            app1["status"] == "success"
            and app2 == app1
            and len([p for p in agent.load_properties() if p["property_id"] == new_pid]) == 1
            and matched_prop.get("size_sqft") == 4500
            and matched_prop.get("bathrooms") == 0
            and matched_prop.get("listing_id") == plot_lid
            and "Bilal Siddiqui" not in props_csv_text
            and "03335554444" not in props_csv_text
            and "owner_name" not in matched_prop
            and "owner_phone" not in matched_prop
            and all("owner_name" not in r for r in public_pending)
            and any(r.get("owner_name") == "Bilal Siddiqui" for r in admin_pending),
            f"new_pid={new_pid}",
        )

        # 8. Missing photo folder/files handled safely with no crash
        shutil.rmtree(listings.UPLOADS_DIR / plot_lid)
        missing_thumb = listings.get_listing_card_thumb(plot_lid)
        missing_gallery = listings.get_listing_gallery_photos(plot_lid)
        check(
            "Missing/deleted photo files return None/[] cleanly without error",
            missing_thumb is None and missing_gallery == [],
        )

        # 9. Part 2 wiring: owner listing prompt isolated to Web (not Slack), plus app.py & admin.py UX guards
        inst_default = brain.build_system_instruction(allow_owner_listing=False)
        inst_web = brain.build_system_instruction(allow_owner_listing=True)
        app_src = (BASE_DIR / "app.py").read_text(encoding="utf-8")
        admin_src = (BASE_DIR / "admin.py").read_text(encoding="utf-8")
        slack_src = (BASE_DIR / "slack_bot.py").read_text(encoding="utf-8")
        check(
            "Owner listing prompt isolated to Web app.py; buyer cards & Super Admin Pending Listings wired",
            "List My Property" not in inst_default
            and "List My Property" in inst_web
            and "allow_owner_listing=True" in app_src
            and "allow_owner_listing" not in slack_src
            and "Photos coming soon" in app_src
            and "Show more" in app_src
            and "View Photos" in app_src
            and "Book a Viewing" in app_src
            and "_rebuild_search_tool_result" in app_src
            and "Pending Listings" in admin_src
            and "include_owner=True" in admin_src,
        )

    finally:
        agent.PROPERTIES_CSV = orig_props
        listings.LISTINGS_DATA_DIR = orig_data_dir
        listings.PENDING_LISTINGS_CSV = orig_pending
        listings.LISTING_OWNERS_CSV = orig_owners
        listings.UPLOADS_DIR = orig_uploads
        if orig_durable_env is None:
            os.environ.pop("DURABLE_STATE_DIR", None)
        else:
            os.environ["DURABLE_STATE_DIR"] = orig_durable_env
        shutil.rmtree(tmp_dir, ignore_errors=True)

    after_hashes = _snapshot_real_files()
    check(
        "Real CSVs, logs, and linked_customers unchanged by SHA-256",
        before_hashes == after_hashes,
        f"verified {len(before_hashes)} files",
    )

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"Summary: {passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
