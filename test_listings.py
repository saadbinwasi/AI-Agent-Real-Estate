"""
test_listings.py - Offline tests for Part 1 owner property listings, EXIF/resize pipeline,
durable idempotency, PII isolation, and backward compatibility with properties.csv.
Runs exclusively on temporary copies/directories; never touches real project data.
"""

from __future__ import annotations

import ast
import hashlib
import io
import os
import re
import shutil
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from PIL import Image

import agent
import brain
import desk_server
import durable
import guards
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
        BASE_DIR / "property_edits.log",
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
    orig_agents = agent.AGENTS_CSV
    orig_slots = agent.AGENT_SLOTS_CSV
    orig_viewings = agent.VIEWINGS_CSV
    orig_alerts = agent.STAFF_ALERTS_LOG
    orig_guard_log = guards.GUARD_LOG_FILE
    orig_data_dir = listings.LISTINGS_DATA_DIR
    orig_pending = listings.PENDING_LISTINGS_CSV
    orig_owners = listings.LISTING_OWNERS_CSV
    orig_uploads = listings.UPLOADS_DIR
    orig_edits_log = listings.PROPERTY_EDITS_LOG
    orig_durable_env = os.environ.get("DURABLE_STATE_DIR")

    tmp_dir = Path(tempfile.mkdtemp(prefix="pt_listings_test_"))
    try:
        shutil.copy2(BASE_DIR / "properties.csv", tmp_dir / "properties.csv")
        shutil.copy2(BASE_DIR / "agents.csv", tmp_dir / "agents.csv")
        shutil.copy2(BASE_DIR / "agent_slots.csv", tmp_dir / "agent_slots.csv")
        shutil.copy2(BASE_DIR / "viewings.csv", tmp_dir / "viewings.csv")
        shutil.copy2(BASE_DIR / "staff_alerts.log", tmp_dir / "staff_alerts.log")
        agent.PROPERTIES_CSV = tmp_dir / "properties.csv"
        agent.AGENTS_CSV = tmp_dir / "agents.csv"
        agent.AGENT_SLOTS_CSV = tmp_dir / "agent_slots.csv"
        agent.VIEWINGS_CSV = tmp_dir / "viewings.csv"
        agent.STAFF_ALERTS_LOG = tmp_dir / "staff_alerts.log"
        guards.GUARD_LOG_FILE = tmp_dir / "guard_log.csv"
        listings.LISTINGS_DATA_DIR = tmp_dir / "listings_data"
        listings.PENDING_LISTINGS_CSV = listings.LISTINGS_DATA_DIR / "pending_listings.csv"
        listings.LISTING_OWNERS_CSV = listings.LISTINGS_DATA_DIR / "listing_owners.csv"
        listings.UPLOADS_DIR = tmp_dir / "uploads"
        listings.PROPERTY_EDITS_LOG = tmp_dir / "property_edits.log"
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
        card_fn_seg = ast.get_source_segment(
            app_src,
            next(n for n in ast.parse(app_src).body if isinstance(n, ast.FunctionDef) and n.name == "_render_single_buyer_card"),
        ) or ""
        check(
            "Owner listing prompt isolated to Web app.py; buyer carousel, dialog gallery & Zameen link wired",
            "List My Property" not in inst_default
            and "List My Property" in inst_web
            and "allow_owner_listing=True" in app_src
            and "allow_owner_listing" not in slack_src
            and "assets" in app_src
            and "photos_coming_soon.png" in app_src
            and (BASE_DIR / "assets" / "photos_coming_soon.png").is_file()
            and "pt-carousel-dots" in app_src
            and "cards_page_" in app_src
            and "View on Zameen.com" in app_src
            and "View Photos" in app_src
            and "Book a Viewing" in app_src
            and "pt-card-btn-spacer" not in app_src
            and "pt-hidden-btn-marker" in app_src
            and "view_photos_placeholder_" in app_src
            and "pt-zameen-placeholder" in app_src
            and "margin-top: auto" in app_src
            and "align-items: stretch" in app_src
            and '[data-testid="stVerticalBlockBorderWrapper"]:has(.pt-buyer-card-marker)' not in app_src
            and '[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .pt-buyer-card-marker)' in app_src
            and "text-overflow: clip" in app_src
            and "st.columns(2" not in card_fn_seg
            and card_fn_seg.index("book_card_") < card_fn_seg.index("view_photos_")
            and "@st.dialog(" in app_src
            and "on_dismiss=_clear_gallery_dialog" in app_src
            and "active_gallery_dialog" in app_src
            and "gallery_fullscreen" in app_src
            and "gallery_photo_idx" in app_src
            and "_gallery_last_pid" in app_src
            and "aspect-ratio: 4 / 3" in app_src
            and "object-fit: cover" in app_src
            and "object-position: center" in app_src
            and "1200px" in app_src
            and "pt-card-badge-overlay" not in app_src
            and "_rebuild_search_tool_result" in app_src
            and "Pending Listings" in admin_src
            and "include_owner=True" in admin_src,
        )

        # 10. Submit in an area with no active agent fails cleanly with zero disk writes
        res_no_agent = listings.submit_listing(
            "rent", "flat", "PECHS Block 2", 140000, 1200, 2, 2,
            "Zoya Tariq", "03005559999",
            [("pechs.jpg", valid_img)],
            submit_token="tok_no_agent",
        )
        all_pending_now = listings.load_pending_listings(include_owner=True)
        check(
            "Submit in area with no active agent fails cleanly with zero CSV/upload writes",
            res_no_agent["status"] == "error"
            and res_no_agent.get("code") == "no_active_agent"
            and all(r.get("area") != "PECHS Block 2" for r in all_pending_now)
            and all(r.get("owner_name") != "Zoya Tariq" for r in all_pending_now),
        )

        # 11. Area-scoped pending loader filters by area first, then attaches owners ONLY for matched IDs
        sub_clifton = listings.submit_listing(
            "rent", "flat", "Clifton", 185000, 1450, 3, 2,
            "Clifton Owner A", "03001110001",
            [("clifton.jpg", valid_img)],
            submit_token="tok_clifton_1",
        )
        sub_gulshan = listings.submit_listing(
            "sale", "house", "Gulshan-e-Iqbal", 42000000, 2700, 4, 4,
            "Gulshan Owner B", "03002220002",
            [("gulshan.jpg", valid_img)],
            submit_token="tok_gulshan_1",
        )
        clifton_lid = sub_clifton["listing_id"]
        gulshan_lid = sub_gulshan["listing_id"]
        hamza_pending = listings.load_pending_listings_for_areas("Clifton;DHA Phase 6;DHA Phase 7", status="pending", include_owner=True)
        saad_pending = listings.load_pending_listings_for_areas("Gulshan-e-Iqbal;Gulistan-e-Jauhar", status="pending", include_owner=True)
        check(
            "Area-filtered pending listings attach owner PII ONLY for matching area IDs",
            [r["listing_id"] for r in hamza_pending] == [clifton_lid]
            and hamza_pending[0].get("owner_name") == "Clifton Owner A"
            and "Gulshan Owner B" not in str(hamza_pending)
            and [r["listing_id"] for r in saad_pending] == [gulshan_lid]
            and saad_pending[0].get("owner_name") == "Gulshan Owner B"
            and "Clifton Owner A" not in str(saad_pending),
        )

        # 12. Out-of-area allowed_areas rejected cleanly before any approve/reject
        out_area_app = listings.approve_listing(clifton_lid, allowed_areas="Gulshan-e-Iqbal")
        out_area_rej = listings.reject_listing(clifton_lid, allowed_areas="North Nazimabad")
        still_pending = listings.load_pending_listings(status="pending")
        check(
            "Out-of-area approve/reject blocked and listing stays pending",
            out_area_app["status"] == "error"
            and out_area_rej["status"] == "error"
            and any(r["listing_id"] == clifton_lid for r in still_pending),
        )

        # 13. Cross-transition blocked + concurrent two-session race approve vs reject
        race_res: List[Dict[str, str]] = []
        barrier = threading.Barrier(2)

        def _race_approve() -> None:
            barrier.wait()
            race_res.append(("approve", listings.approve_listing(clifton_lid, allowed_areas="Clifton")["status"]))

        def _race_reject() -> None:
            barrier.wait()
            race_res.append(("reject", listings.reject_listing(clifton_lid, allowed_areas="Clifton")["status"]))

        t1 = threading.Thread(target=_race_approve)
        t2 = threading.Thread(target=_race_reject)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        statuses_only = [s for _, s in race_res]
        post_race_row = next(r for r in listings.load_pending_listings() if r["listing_id"] == clifton_lid)
        cross_rej_after_app = listings.reject_listing(clifton_lid)
        cross_app_after_rej = listings.approve_listing(rej_lid)
        check(
            "Concurrent approve vs reject allows exactly one winner and cross-transitions fail",
            statuses_only.count("success") == 1
            and statuses_only.count("error") == 1
            and post_race_row["status"] in ("approved", "rejected")
            and (cross_rej_after_app["status"] == "error" if post_race_row["status"] == "approved" else True)
            and cross_app_after_rej["status"] == "error",
            f"race={race_res}, final={post_race_row['status']}",
        )

        # 14. Deactivation succeeds with orphaned pending listings & find_orphaned_pending_listings detects them
        sub_ayesha = listings.submit_listing(
            "rent", "portion", "North Nazimabad", 75000, 1500, 3, 2,
            "NN Owner C", "03003330003",
            [("nn.jpg", valid_img)],
            submit_token="tok_nn_orphan",
        )
        nn_lid = sub_ayesha["listing_id"]
        deact_res = agent.deactivate_agent_safely("Ayesha")
        orphaned = listings.find_orphaned_pending_listings("North Nazimabad;Bahadurabad")
        check(
            "Deactivation succeeds with orphaned pending listings and detects them without modifying status",
            deact_res["status"] == "success"
            and any(o["listing_id"] == nn_lid and o["area"] == "North Nazimabad" for o in orphaned)
            and next(r["status"] for r in listings.load_pending_listings() if r["listing_id"] == nn_lid) == "pending",
        )

        # 15. Hybrid Review Part 2 UI checks (app.py bilingual no-agent & admin.py 5-tab + agent area tab + notices)
        check(
            "Hybrid Review UI wired in app.py and admin.py (bilingual guard, 5 SA tabs, agent area tab, orphan notices)",
            "Abhi is area mein humara koi agent nahi hai." in app_src
            and "no_active_agent" in app_src
            and "load_pending_listings_for_areas(me[\"areas\"]" in admin_src
            and "allowed_areas=me[\"areas\"]" in admin_src
            and "No active agent" in admin_src
            and "pending listings hain." in admin_src
            and "Aap Pending Listings tab se approve ya reject kar sakte hain." in admin_src
            and admin_src.count("Pending Listings (") >= 2,
        )

        # 16. Zameen URL validator unit test (extracted directly from app.py)
        app_tree = ast.parse(app_src)
        z_ns: Dict[str, Any] = {"Any": Any, "urlparse": urlparse}
        for node in app_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_is_valid_zameen_url":
                seg = ast.get_source_segment(app_src, node)
                assert seg
                exec(seg, z_ns)
                break
        z_fn = z_ns["_is_valid_zameen_url"]
        check(
            "_is_valid_zameen_url validates https zameen.com URLs only",
            z_fn("https://www.zameen.com/sample/109") is True
            and z_fn("https://zameen.com/property/1") is True
            and z_fn("http://www.zameen.com/sample/109") is False
            and z_fn("https://evilzameen.com/sample/109") is False
            and z_fn("https://example.com") is False
            and z_fn("") is False,
        )

        # 17. Fix 1: _message_should_show_cards shows cards only on search/explicit re-show, never booking follow-ups
        vis_ns: Dict[str, Any] = {"Any": Any, "Dict": Dict, "List": List, "re": re}
        vis_wanted = {"_collect_buyer_cards", "_is_explicit_reshow_request", "_message_should_show_cards"}
        for node in app_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in vis_wanted:
                seg = ast.get_source_segment(app_src, node)
                assert seg
                exec(seg, vis_ns)
        should_show_fn = vis_ns["_message_should_show_cards"]
        p109 = {"property_id": "109", "area": "Clifton", "type": "flat", "listing": "rent", "status": "available"}
        p130 = {"property_id": "130", "area": "Clifton", "type": "flat", "listing": "rent", "status": "available"}
        p101 = {"property_id": "101", "area": "Gulshan-e-Iqbal", "type": "flat", "listing": "rent", "status": "available"}
        convo = [
            {"role": "user", "content": "Clifton mein rent ke flats dikhao"},
            {
                "role": "assistant",
                "content": "Clifton mein yeh flats hain.",
                "tools": [{"name": "search_properties", "args": {"area": "Clifton", "listing": "rent"}, "result": {"status": "success", "properties": [p109, p130]}}],
            },
            {"role": "user", "content": "I would like to book a viewing for Property 109 in Clifton."},
            {
                "role": "assistant",
                "content": "Apna naam aur waqt batayein.",
                "tools": [{"name": "search_properties", "args": {"property_id": "109"}, "result": {"status": "success", "properties": [p109]}}],
            },
            {"role": "user", "content": "Ali kal 4 baje"},
            {
                "role": "assistant",
                "content": "Please review the details below and click Confirm to book this viewing.",
                "is_staged": True,
                "tools": [{"name": "search_properties", "args": {"property_id": "109"}, "result": {"status": "success", "properties": [p109]}}],
            },
            {
                "role": "assistant",
                "content": "Aapki viewing confirm ho gayi hai.",
                "booking_success": "Confirmed",
                "tools": [
                    {"name": "search_properties", "args": {"property_id": "109"}, "result": {"status": "success", "properties": [p109]}},
                    {"name": "book_viewing", "args": {"property_id": "109"}, "result": {"status": "success"}},
                ],
            },
            {"role": "user", "content": "Show photos of Property 109 again"},
            {
                "role": "assistant",
                "content": "Yeh rahi Property 109.",
                "tools": [{"name": "search_properties", "args": {"property_id": "109"}, "result": {"status": "success", "properties": [p109]}}],
            },
            {"role": "user", "content": "Gulshan mein rent ke flats dikhao"},
            {
                "role": "assistant",
                "content": "Gulshan mein yeh property hai.",
                "tools": [{"name": "search_properties", "args": {"area": "Gulshan-e-Iqbal", "listing": "rent"}, "result": {"status": "success", "properties": [p101]}}],
            },
        ]
        check(
            "_message_should_show_cards hides follow-up/staged/booking cards and supports new search & re-show",
            should_show_fn(convo, 1) is True
            and should_show_fn(convo, 3) is False
            and should_show_fn(convo, 5) is False
            and should_show_fn(convo, 6) is False
            and should_show_fn(convo, 8) is True
            and should_show_fn(convo, 10) is True,
        )

        # 18. Fix 2: _derive_card_booking_state & durable card_selections persistence across refresh
        lock_ns: Dict[str, Any] = {"Any": Any, "Dict": Dict, "List": List, "Optional": Any, "re": re}
        exec("from typing import Any, Dict, List, Optional\n", lock_ns)
        lock_wanted = {
            "_collect_buyer_cards",
            "_is_explicit_reshow_request",
            "_message_should_show_cards",
            "_is_change_of_mind_message",
            "_derive_card_booking_state",
        }
        for node in app_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in lock_wanted:
                seg = ast.get_source_segment(app_src, node)
                assert seg
                exec(seg, lock_ns)
        derive_fn = lock_ns["_derive_card_booking_state"]

        base_search_msgs = [
            {"role": "user", "content": "Clifton mein rent ke flats dikhao"},
            {
                "role": "assistant",
                "content": "Clifton mein yeh flats hain.",
                "tools": [{"name": "search_properties", "args": {"area": "Clifton", "listing": "rent"}, "result": {"status": "success", "properties": [p109, p130]}}],
            },
        ]
        sel_click = {"search_msg_idx": 1, "property_id": "109", "after_msg_count": 2}
        # Persist selection via durable.save_state & reload (simulated page refresh)
        durable.save_state("card_selections", "CH-TESTCARD1", sel_click)
        reloaded_sel = durable.load_state("card_selections", "CH-TESTCARD1")
        st_click = derive_fn(base_search_msgs, None, reloaded_sel)
        st_pending = derive_fn(
            base_search_msgs + [{"role": "assistant", "content": "Please review...", "is_staged": True}],
            pending_action={"name": "book_viewing", "args": {"property_id": "109"}},
            card_selection=reloaded_sel,
        )
        # Confirmed booking locks group 1 on 109
        confirmed_msgs = base_search_msgs + [
            {
                "role": "assistant",
                "content": "Confirmed.",
                "booking_success": "Booking PT-TST111 confirmed",
                "tools": [{"name": "book_viewing", "args": {"property_id": "109"}, "result": {"status": "success", "booking_id": "PT-TST111", "message": "Viewing confirmed for Property ID 109"}}],
            }
        ]
        st_confirmed = derive_fn(confirmed_msgs, None, None)

        # Unlock scenarios before confirm:
        st_confirm_cancel = derive_fn(
            base_search_msgs + [{"role": "assistant", "content": "Cancelled.", "tools": [{"name": "book_viewing", "args": {"property_id": "109"}, "result": {"status": "cancelled"}}]}],
            None,
            sel_click,
        )
        st_book_fail = derive_fn(
            base_search_msgs + [{"role": "assistant", "content": "Slot taken.", "tools": [{"name": "book_viewing", "args": {"property_id": "109"}, "result": {"status": "error"}}]}],
            None,
            sel_click,
        )
        st_turn_error = derive_fn(
            base_search_msgs + [{"role": "assistant", "content": "API quota exceeded", "error": True}],
            None,
            sel_click,
        )
        st_change_mind = derive_fn(
            base_search_msgs + [{"role": "user", "content": "Actually I changed my mind, show another property"}],
            None,
            sel_click,
        )

        # Cancel_viewing unlock: DIFFERENT property keeps 109 locked; SAME property (via message text, no property_id key!) unlocks
        st_cancel_other = derive_fn(
            confirmed_msgs + [
                {"role": "assistant", "content": "Cancelled 130.", "tools": [{"name": "cancel_viewing", "args": {"booking_id": "PT-OLD999"}, "result": {"status": "success", "booking_id": "PT-OLD999", "message": "Your viewing (Booking ID PT-OLD999) for Property ID 130 has been successfully cancelled."}}]}
            ],
            None,
            None,
        )
        st_cancel_same = derive_fn(
            confirmed_msgs + [
                {"role": "assistant", "content": "Cancelled 109.", "tools": [{"name": "cancel_viewing", "args": {"booking_id": "PT-TST111"}, "result": {"status": "success", "booking_id": "PT-TST111", "message": "Your viewing (Booking ID PT-TST111) for Property ID 109 has been successfully cancelled."}}]}
            ],
            None,
            None,
        )
        # New property search renders active buttons
        st_new_search = derive_fn(
            confirmed_msgs + [
                {"role": "user", "content": "Gulshan mein rent ke flats dikhao"},
                {"role": "assistant", "content": "Gulshan list.", "tools": [{"name": "search_properties", "args": {"area": "Gulshan-e-Iqbal", "listing": "rent"}, "result": {"status": "success", "properties": [p101]}}]},
            ],
            None,
            sel_click,
        )
        check(
            "_derive_card_booking_state locks/labels Selected, persists via durable, and enforces smart unlock rules",
            st_click["locked_search_idx"] == 1
            and st_click["selected_pid"] == "109"
            and st_pending["locked_search_idx"] == 1
            and st_pending["selected_pid"] == "109"
            and st_confirmed["locked_search_idx"] == 1
            and st_confirmed["selected_pid"] == "109"
            and st_confirm_cancel["locked_search_idx"] is None
            and st_book_fail["locked_search_idx"] is None
            and st_turn_error["locked_search_idx"] is None
            and st_change_mind["locked_search_idx"] is None
            and st_cancel_other["locked_search_idx"] == 1
            and st_cancel_other["selected_pid"] == "109"
            and st_cancel_same["locked_search_idx"] is None
            and st_new_search["locked_search_idx"] is None,
        )

        # 19. Agent edits approved owner listing + preserves other rows/columns + writes audit log
        sub_edit = listings.submit_listing(
            "rent", "flat", "Clifton", 175000, 1400, 3, 2,
            "Clifton Edit Owner", "03004440004",
            [("orig1.jpg", valid_img), ("orig2.png", _make_png_bytes(1000, 800))],
            submit_token="tok_edit_flat",
        )
        edit_lid = sub_edit["listing_id"]
        app_edit = listings.approve_listing(edit_lid)
        edit_pid = app_edit["property_id"]
        before_other_rows = [p for p in agent.load_properties() if p["property_id"] != edit_pid]

        res_auth_edit = listings.update_property_by_agent(
            agent_name="Hamza",
            property_id=edit_pid,
            price_pkr="195000",
            bedrooms="4",
            bathrooms="3",
            size_sqft="1650",
            new_photos=[("added3.jpg", valid_img)],
            remove_photo_names=["photo_1.jpg"],
        )
        after_all = agent.load_properties()
        edited_prop = next(p for p in after_all if p["property_id"] == edit_pid)
        after_other_rows = [p for p in after_all if p["property_id"] != edit_pid]
        edit_entries = listings.list_property_photo_entries(edited_prop)
        edit_entry_names = [e["filename"] for e in edit_entries]
        log_text = listings.PROPERTY_EDITS_LOG.read_text(encoding="utf-8") if listings.PROPERTY_EDITS_LOG.exists() else ""
        check(
            "Authorized agent edits listing details/photos, preserves other rows, and logs audit trail",
            res_auth_edit["status"] == "success"
            and edited_prop["price_pkr"] == 195000
            and edited_prop["bedrooms"] == 4
            and edited_prop["bathrooms"] == 3
            and edited_prop["size_sqft"] == 1650
            and edited_prop["area"] == "Clifton"
            and edited_prop["type"] == "flat"
            and edited_prop["listing"] == "rent"
            and after_other_rows == before_other_rows
            and edit_entry_names == ["photo_2.png", "photo_3.jpg"]
            and not (listings.UPLOADS_DIR / edit_lid / "photo_1.jpg").exists()
            and not (listings.UPLOADS_DIR / edit_lid / "thumb_1.jpg").exists()
            and (listings.UPLOADS_DIR / edit_lid / "thumb_3.jpg").exists()
            and "agent=Hamza" in log_text
            and f"property_id={edit_pid}" in log_text
            and "price_pkr=175000->195000" in log_text,
            f"photos={edit_entry_names}",
        )

        # 20. Out-of-area and inactive agents rejected by backend permission check with zero changes
        csv_hash_before = _sha256_file(agent.PROPERTIES_CSV)
        log_hash_before = _sha256_file(listings.PROPERTY_EDITS_LOG)
        res_out_area = listings.update_property_by_agent(
            agent_name="Saad",
            property_id=edit_pid,
            price_pkr=250000,
            bedrooms=3,
            bathrooms=2,
            size_sqft=1500,
        )
        nn_old_prop = next(
            p for p in agent.load_properties()
            if listings.area_covers("North Nazimabad", p.get("area", ""))
        )
        res_inactive = listings.update_property_by_agent(
            agent_name="Ayesha",
            property_id=nn_old_prop["property_id"],
            price_pkr=99000,
            bedrooms=nn_old_prop["bedrooms"],
            bathrooms=nn_old_prop.get("bathrooms", ""),
            size_sqft=nn_old_prop.get("size_sqft", ""),
        )
        check(
            "Out-of-area and inactive agents rejected cleanly with zero CSV/log changes",
            res_out_area["status"] == "error"
            and res_inactive["status"] == "error"
            and _sha256_file(agent.PROPERTIES_CSV) == csv_hash_before
            and _sha256_file(listings.PROPERTY_EDITS_LOG) == log_hash_before,
        )

        # 21. Plot edit allows 0 bedrooms and 0 bathrooms; rejects negative/non-numeric
        res_plot_edit = listings.update_property_by_agent(
            agent_name="Hamza",
            property_id=new_pid,
            price_pkr=52000000,
            bedrooms=0,
            bathrooms=0,
            size_sqft=4500,
        )
        plot_prop_after = agent.search_properties(property_id=new_pid)["properties"][0]
        res_plot_neg = listings.update_property_by_agent(
            agent_name="Hamza",
            property_id=new_pid,
            price_pkr=52000000,
            bedrooms=-1,
            bathrooms=0,
            size_sqft=4500,
        )
        check(
            "Plot edit allows 0 bedrooms and 0 bathrooms and rejects negative counts",
            res_plot_edit["status"] == "success"
            and plot_prop_after["bedrooms"] == 0
            and plot_prop_after["bathrooms"] == 0
            and plot_prop_after["price_pkr"] == 52000000
            and res_plot_neg["status"] == "error",
        )

        # 22. Old property price-only edit preserves blank size_sqft and bathrooms
        old_seed_prop = next(
            p for p in agent.load_properties()
            if not p.get("listing_id")
            and str(p.get("size_sqft", "")).strip() == ""
            and str(p.get("bathrooms", "")).strip() == ""
            and listings.area_covers("Clifton;DHA Phase 6;DHA Phase 7", p.get("area", ""))
        )
        old_seed_pid = old_seed_prop["property_id"]
        orig_seed_price = int(old_seed_prop["price_pkr"])
        res_old_price_only = listings.update_property_by_agent(
            agent_name="Hamza",
            property_id=old_seed_pid,
            price_pkr=orig_seed_price + 50000,
            bedrooms=old_seed_prop["bedrooms"],
            bathrooms="",
            size_sqft="",
        )
        old_seed_after = next(p for p in agent.load_properties() if p["property_id"] == old_seed_pid)
        check(
            "Old property price-only edit preserves blank size_sqft and bathrooms",
            res_old_price_only["status"] == "success"
            and old_seed_after["price_pkr"] == orig_seed_price + 50000
            and old_seed_after["size_sqft"] == ""
            and old_seed_after["bathrooms"] == "",
            f"pid={old_seed_pid}",
        )

        # 23. Invalid numbers (0, negative, non-numeric) and bad/oversized/>6 photos rejected with zero changes
        csv_hash_pre_invalid = _sha256_file(agent.PROPERTIES_CSV)
        inv_zero_price = listings.update_property_by_agent("Hamza", old_seed_pid, 0, 3, "", "")
        inv_neg_price = listings.update_property_by_agent("Hamza", old_seed_pid, -100, 3, "", "")
        inv_str_price = listings.update_property_by_agent("Hamza", old_seed_pid, "abc", 3, "", "")
        inv_zero_bed = listings.update_property_by_agent("Hamza", old_seed_pid, 250000, 0, "", "")
        inv_zero_bath = listings.update_property_by_agent("Hamza", old_seed_pid, 250000, 3, 0, "")
        inv_neg_size = listings.update_property_by_agent("Hamza", old_seed_pid, 250000, 3, 2, -50)
        inv_bad_photo = listings.update_property_by_agent(
            "Hamza", old_seed_pid, 250000, 3, "", "",
            new_photos=[("fake.jpg", b"not an image")],
        )
        inv_big_photo = listings.update_property_by_agent(
            "Hamza", old_seed_pid, 250000, 3, "", "",
            new_photos=[("big.jpg", oversized)],
        )
        inv_too_many = listings.update_property_by_agent(
            "Hamza", old_seed_pid, 250000, 3, "", "",
            new_photos=[(f"p{i}.png", _make_png_bytes(300, 300)) for i in range(7)],
        )
        check(
            "Zero, negative, non-numeric fields and invalid/oversized/>6 photos rejected with zero CSV changes",
            all(
                r["status"] == "error"
                for r in (
                    inv_zero_price, inv_neg_price, inv_str_price, inv_zero_bed,
                    inv_zero_bath, inv_neg_size, inv_bad_photo, inv_big_photo, inv_too_many,
                )
            )
            and _sha256_file(agent.PROPERTIES_CSV) == csv_hash_pre_invalid,
        )

        # 24. Old property photo add & remove works without losing existing photos and preserves EXIF stripping
        res_old_add = listings.update_property_by_agent(
            "Hamza", old_seed_pid, orig_seed_price + 50000, old_seed_prop["bedrooms"], "", "",
            new_photos=[("seed1.jpg", valid_img), ("seed2.png", _make_png_bytes(900, 700))],
        )
        res_old_swap = listings.update_property_by_agent(
            "Hamza", old_seed_pid, orig_seed_price + 50000, old_seed_prop["bedrooms"], "", "",
            new_photos=[("seed3.jpg", valid_img)],
            remove_photo_names=["photo_1.jpg"],
        )
        old_entries = listings.list_property_photo_entries(old_seed_after)
        old_gallery = listings.get_listing_gallery_photos(old_seed_pid)
        old_thumb = listings.get_listing_card_thumb(old_seed_pid)
        with Image.open(old_gallery[-1]) as old_last_im:
            old_exif_count = len(old_last_im.getexif())
            old_full_edge = max(old_last_im.size)
        check(
            "Old property uploads/<pid>/ supports safe photo add & remove without losing existing photos",
            res_old_add["status"] == "success"
            and res_old_swap["status"] == "success"
            and [e["filename"] for e in old_entries] == ["photo_2.png", "photo_3.jpg"]
            and len(old_gallery) == 2
            and old_thumb is not None and Path(old_thumb).name == "thumb_2.png"
            and old_exif_count == 0
            and old_full_edge == 1600,
        )

        # 25. admin.py wires row-based Edit column & st.dialog to update_property_by_agent & list_property_photo_entries
        admin_latest = (BASE_DIR / "admin.py").read_text(encoding="utf-8")
        admin_tree = ast.parse(admin_latest)
        clear_ns: Dict[str, Any] = {
            "st": type("_FakeSt", (), {
                "session_state": {
                    "active_edit_prop_dialog": {"property_id": "109", "agent_name": "Hamza"},
                    "edit_price_109": "999999",
                    "edit_beds_109": "5",
                    "edit_baths_109": "4",
                    "edit_size_109": "2000",
                    "edit_status_109": "booked",
                    "edit_zameen_109": "https://www.zameen.com/Property/109.html",
                    "edit_pending_booked_confirm_109": [{"customer_name": "Ali"}],
                    "edit_rem_109_photo_1.jpg": True,
                    "edit_upload_ver_109": 1,
                    "admin_agent": "Hamza",
                }
            })()
        }
        for node in admin_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_clear_edit_prop_dialog":
                seg = ast.get_source_segment(admin_latest, node)
                assert seg
                exec(seg, clear_ns)
                break
        clear_ns["_clear_edit_prop_dialog"]()
        ss_after_clear = clear_ns["st"].session_state
        check(
            "admin.py wires row Edit buttons and st.dialog cleanly (without old dropdown) and clears stale dialog state",
            "row_edit_" in admin_latest
            and "@st.dialog(\"Edit Property\"" in admin_latest
            and "on_dismiss=_clear_edit_prop_dialog" in admin_latest
            and "active_edit_prop_dialog" in admin_latest
            and "agent_edit_select_" not in admin_latest
            and "update_property_by_agent(" in admin_latest
            and "list_property_photo_entries(edit_prop)" in admin_latest
            and "agent_prop_edit_notice" in admin_latest
            and "Read-only: ID #" in admin_latest
            and "Save Changes" in admin_latest
            and "edit_rem_" in admin_latest
            and "edit_status_" in admin_latest
            and "edit_zameen_" in admin_latest
            and "edit_pending_booked_confirm_" in admin_latest
            and "confirm_booked_with_viewings=confirm_with_viewings" in admin_latest
            and "Confirm: Mark as Booked" in admin_latest
            and "active_edit_prop_dialog" not in ss_after_clear
            and "edit_price_109" not in ss_after_clear
            and "edit_status_109" not in ss_after_clear
            and "edit_zameen_109" not in ss_after_clear
            and "edit_pending_booked_confirm_109" not in ss_after_clear
            and "edit_rem_109_photo_1.jpg" not in ss_after_clear
            and ss_after_clear.get("edit_upload_ver_109") == 2
            and ss_after_clear.get("admin_agent") == "Hamza",
        )

        # 26. Agent direct add_property_by_agent publishes available property immediately (with & without photos)
        pending_count_before_add = len(listings.load_pending_listings(include_owner=True))
        res_add_nophoto = listings.add_property_by_agent(
            agent_name="Hamza",
            listing="sale",
            prop_type="house",
            area="DHA Phase 6",
            price_pkr="58000000",
            size_sqft="4500",
            bedrooms="5",
            bathrooms="5",
            photos=None,
            submit_token="tok_direct_nophoto",
        )
        res_add_photos = listings.add_property_by_agent(
            agent_name="Hamza",
            listing="rent",
            prop_type="flat",
            area="Clifton",
            price_pkr="160000",
            size_sqft="1400",
            bedrooms="3",
            bathrooms="2",
            photos=[("front.jpg", valid_img), ("lounge.png", _make_png_bytes(1000, 800))],
            submit_token="tok_direct_photos",
        )
        added_pid1 = res_add_nophoto.get("property_id", "")
        added_pid2 = res_add_photos.get("property_id", "")
        search_added1 = agent.search_properties(property_id=added_pid1)["properties"]
        search_added2 = agent.search_properties(property_id=added_pid2)["properties"]
        added2_gallery = listings.get_listing_gallery_photos(added_pid2)
        added2_thumb = listings.get_listing_card_thumb(added_pid2)
        with Image.open(added2_gallery[0]) as add_im0:
            add_exif_cnt = len(add_im0.getexif())
            add_full_max = max(add_im0.size)
        log_after_add = listings.PROPERTY_EDITS_LOG.read_text(encoding="utf-8") if listings.PROPERTY_EDITS_LOG.exists() else ""
        check(
            "add_property_by_agent publishes available properties directly with optional photos and logs addition",
            res_add_nophoto["status"] == "success"
            and res_add_photos["status"] == "success"
            and added_pid1 != added_pid2
            and len(listings.load_pending_listings(include_owner=True)) == pending_count_before_add
            and len(search_added1) == 1
            and search_added1[0]["status"] == "available"
            and search_added1[0].get("listing_id", "") == ""
            and listings.get_listing_gallery_photos(added_pid1) == []
            and len(search_added2) == 1
            and search_added2[0]["price_pkr"] == 160000
            and len(added2_gallery) == 2
            and added2_thumb is not None and Path(added2_thumb).is_file()
            and add_exif_cnt == 0
            and add_full_max == 1600
            and f"property_id={added_pid1}" in log_after_add
            and "action=added" in log_after_add
            and "agent=Hamza" in log_after_add,
        )

        # 27. Plot 0/0 allowed; non-plot 0 baths, out-of-area, and inactive agent rejected
        csv_hash_pre_add_checks = _sha256_file(agent.PROPERTIES_CSV)
        res_add_plot = listings.add_property_by_agent(
            "Hamza", "sale", "plot", "DHA Phase 7", 45000000, 4500, 0, 0, submit_token="tok_add_plot"
        )
        hash_after_plot = _sha256_file(agent.PROPERTIES_CSV)
        res_add_flat_zero_bath = listings.add_property_by_agent(
            "Hamza", "rent", "flat", "Clifton", 150000, 1200, 2, 0, submit_token="tok_add_flat0"
        )
        res_add_out_area = listings.add_property_by_agent(
            "Saad", "rent", "flat", "Clifton", 150000, 1200, 2, 2, submit_token="tok_add_out"
        )
        res_add_inactive = listings.add_property_by_agent(
            "Ayesha", "rent", "portion", "North Nazimabad", 70000, 1400, 3, 2, submit_token="tok_add_inact"
        )
        check(
            "add_property_by_agent allows plot 0/0 and rejects non-plot 0 baths, out-of-area, and inactive agents",
            csv_hash_pre_add_checks != hash_after_plot
            and res_add_plot["status"] == "success"
            and agent.search_properties(property_id=res_add_plot["property_id"])["properties"][0]["bathrooms"] == 0
            and res_add_flat_zero_bath["status"] == "error"
            and res_add_out_area["status"] == "error"
            and res_add_inactive["status"] == "error"
            and _sha256_file(agent.PROPERTIES_CSV) == hash_after_plot,
        )

        # 28. Failed submission is NOT remembered by double-click guard; valid resubmit with same token succeeds once
        count_pre_retry = len(agent.load_properties())
        res_retry_fail = listings.add_property_by_agent(
            "Hamza", "rent", "flat", "Clifton", 0, 1200, 2, 2,
            photos=[("bad.jpg", b"corrupt-not-image")],
            submit_token="tok_add_retry",
        )
        res_retry_ok1 = listings.add_property_by_agent(
            "Hamza", "rent", "flat", "Clifton", 165000, 1200, 2, 2,
            photos=[("ok.jpg", valid_img)],
            submit_token="tok_add_retry",
        )
        res_retry_ok2 = listings.add_property_by_agent(
            "Hamza", "rent", "flat", "Clifton", 165000, 1200, 2, 2,
            photos=[("ok.jpg", valid_img)],
            submit_token="tok_add_retry",
        )
        check(
            "Failed add submission is not cached by durable.run_once; corrected retry with same token creates exactly 1 property",
            res_retry_fail["status"] == "error"
            and res_retry_ok1["status"] == "success"
            and res_retry_ok2["status"] == "success"
            and res_retry_ok2["property_id"] == res_retry_ok1["property_id"]
            and len(agent.load_properties()) == count_pre_retry + 1,
        )

        # 29. admin.py wires Add Property button & st.dialog and _clear_add_prop_dialog cleans state
        add_clear_ns: Dict[str, Any] = {
            "st": type("_FakeStAdd", (), {
                "session_state": {
                    "active_add_prop_dialog": True,
                    "add_prop_submit_token": "abc123",
                    "add_prop_price": "50000000",
                    "add_prop_area": "Clifton",
                    "add_prop_zameen": "https://www.zameen.com/Property/add.html",
                    "add_upload_ver": 0,
                    "admin_agent": "Hamza",
                }
            })()
        }
        for node in admin_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_clear_add_prop_dialog":
                seg = ast.get_source_segment(admin_latest, node)
                assert seg
                exec(seg, add_clear_ns)
                break
        add_clear_ns["_clear_add_prop_dialog"]()
        ss_add_after = add_clear_ns["st"].session_state
        check(
            "admin.py wires Add Property st.dialog, on_dismiss=_clear_add_prop_dialog, and add_property_by_agent",
            '"Add Property"' in admin_latest
            and '@st.dialog("Add Property"' in admin_latest
            and "on_dismiss=_clear_add_prop_dialog" in admin_latest
            and "add_property_by_agent(" in admin_latest
            and "add_prop_submit_token" in admin_latest
            and "add_prop_zameen" in admin_latest
            and "active_add_prop_dialog" not in ss_add_after
            and "add_prop_submit_token" not in ss_add_after
            and "add_prop_price" not in ss_add_after
            and "add_prop_zameen" not in ss_add_after
            and ss_add_after.get("add_upload_ver") == 1
            and ss_add_after.get("admin_agent") == "Hamza",
        )

        # 30. Status available -> booked (no viewings) logs old->new & rejects invalid/unauthorized
        res_bad_stat = listings.update_property_by_agent(
            "Hamza", added_pid1, 58000000, 5, 5, 4500, status="pending"
        )
        res_out_stat = listings.update_property_by_agent(
            "Saad", added_pid1, 58000000, 5, 5, 4500, status="booked"
        )
        res_mark_booked_no_v = listings.update_property_by_agent(
            "Hamza", added_pid1, 58000000, 5, 5, 4500, status="booked"
        )
        log_after_stat = listings.PROPERTY_EDITS_LOG.read_text(encoding="utf-8")
        check(
            "Status update to booked without viewings succeeds, logs status=available->booked, and blocks invalid/out-of-area",
            res_bad_stat["status"] == "error"
            and res_out_stat["status"] == "error"
            and res_mark_booked_no_v["status"] == "success"
            and f"property_id={added_pid1}" in log_after_stat
            and "status=available->booked" in log_after_stat,
        )

        # 31. Marking booked WITH upcoming viewings returns confirm_needed, and confirmation preserves all viewings
        agent.ensure_slots(14)
        hamza_free_slot = next(
            s for s in agent.load_slots()
            if s.get("agent_name", "").strip() == "Hamza"
            and s.get("status", "").strip().lower() == "free"
            and datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M") > datetime.now()
        )
        future_vt = f"{hamza_free_slot['date'].strip()} {hamza_free_slot['time'].strip()}"
        book_pre_res = agent.book_viewing("Ali Raza", added_pid2, future_vt, dry_run=False)
        pre_booked_bid = book_pre_res.get("booking_id", "")
        csv_hash_before_confirm = _sha256_file(agent.PROPERTIES_CSV)
        res_need_confirm = listings.update_property_by_agent(
            "Hamza", added_pid2, 160000, 3, 2, 1400, status="booked", confirm_booked_with_viewings=False
        )
        csv_hash_after_need_confirm = _sha256_file(agent.PROPERTIES_CSV)
        res_confirmed_booked = listings.update_property_by_agent(
            "Hamza", added_pid2, 160000, 3, 2, 1400, status="booked", confirm_booked_with_viewings=True
        )
        viewings_after_mark = agent.load_viewings()
        slot_after_mark = next(
            s for s in agent.load_slots()
            if s.get("agent_name", "").strip() == "Hamza"
            and s.get("date", "").strip() == hamza_free_slot["date"].strip()
            and s.get("time", "").strip() == hamza_free_slot["time"].strip()
        )
        check(
            "Marking booked with upcoming viewings requires confirmation and keeps existing viewings intact",
            book_pre_res["status"] == "success"
            and res_need_confirm["status"] == "confirm_needed"
            and len(res_need_confirm.get("upcoming_viewings", [])) == 1
            and res_need_confirm["upcoming_viewings"][0]["customer_name"] == "Ali Raza"
            and csv_hash_after_need_confirm == csv_hash_before_confirm
            and res_confirmed_booked["status"] == "success"
            and slot_after_mark["status"] == "booked"
            and slot_after_mark["customer_name"] == "Ali Raza"
            and any(v.get("booking_id") == pre_booked_bid and v.get("status") == "booked" for v in viewings_after_mark),
        )

        # 32. Booked property never appears in searches, cards, chat, Slack, or MCP and cannot be booked
        collect_cards_fn = vis_ns["_collect_buyer_cards"]
        gen_search_booked = agent.search_properties(area="Clifton", listing="rent")
        id_search_booked = agent.search_properties(property_id=added_pid2)
        mcp_search_booked = desk_server.desk_search_properties(area="Clifton", listing="rent")
        cards_gen_booked = collect_cards_fn({"tools": [{"name": "search_properties", "result": gen_search_booked}]})
        cards_id_booked = collect_cards_fn({"tools": [{"name": "search_properties", "result": id_search_booked}]})

        # Pick another free slot so slot availability doesn't mask property-booked rejection
        next_free_slot = next(
            s for s in agent.load_slots()
            if s.get("agent_name", "").strip() == "Hamza"
            and s.get("status", "").strip().lower() == "free"
            and datetime.strptime(f"{s['date'].strip()} {s['time'].strip()}", "%Y-%m-%d %H:%M") > datetime.now()
        )
        next_vt = f"{next_free_slot['date'].strip()} {next_free_slot['time'].strip()}"
        dry_book_blocked = agent.book_viewing("Sana Tariq", added_pid2, next_vt, dry_run=True)
        real_book_blocked = agent.book_viewing("Sana Tariq", added_pid2, next_vt, dry_run=False)
        mcp_book_blocked = desk_server.desk_book_viewing("Sana Tariq", added_pid2, next_vt, dry_run=True)

        # Restoring status -> available brings property back to search, cards, MCP, and booking
        res_reavail = listings.update_property_by_agent(
            "Hamza", added_pid2, 160000, 3, 2, 1400, status="available"
        )
        gen_search_avail = agent.search_properties(area="Clifton", listing="rent")
        mcp_search_avail = desk_server.desk_search_properties(area="Clifton", listing="rent")
        cards_avail = collect_cards_fn({"tools": [{"name": "search_properties", "result": gen_search_avail}]})
        dry_book_avail = agent.book_viewing("Sana Tariq", added_pid2, next_vt, dry_run=True)
        check(
            "Booked property stays hidden from search/cards/MCP and cannot be booked until set back to available",
            all(str(p["property_id"]) != added_pid2 for p in gen_search_booked["properties"])
            and all(str(p["property_id"]) != added_pid2 for p in mcp_search_booked.get("properties", []))
            and all(str(p["property_id"]) != added_pid2 for p in id_search_booked["similar_available"])
            and all(str(p["property_id"]) != added_pid2 for p in cards_gen_booked)
            and all(str(p["property_id"]) != added_pid2 for p in cards_id_booked)
            and dry_book_blocked["status"] == "error"
            and real_book_blocked["status"] == "error"
            and mcp_book_blocked["status"] == "error"
            and res_reavail["status"] == "success"
            and any(str(p["property_id"]) == added_pid2 for p in gen_search_avail["properties"])
            and any(str(p["property_id"]) == added_pid2 for p in mcp_search_avail.get("properties", []))
            and any(str(p["property_id"]) == added_pid2 for p in cards_avail)
            and dry_book_avail["status"] == "needs_confirmation",
        )

        # 33. Zameen.com URL validation on Add & Edit (only https zameen.com, invalid not cached, clearable)
        z_bad_http = listings.add_property_by_agent(
            "Hamza", "sale", "flat", "Clifton", 25000000, 1600, 3, 3,
            listing_url="http://www.zameen.com/Property/bad-1", submit_token="tok_z_retry"
        )
        z_bad_domain = listings.add_property_by_agent(
            "Hamza", "sale", "flat", "Clifton", 25000000, 1600, 3, 3,
            listing_url="https://example.com/zameen.com", submit_token="tok_z_retry"
        )
        z_good_add = listings.add_property_by_agent(
            "Hamza", "sale", "flat", "Clifton", 25000000, 1600, 3, 3,
            listing_url="https://www.zameen.com/Property/clifton-good-123.html", submit_token="tok_z_retry"
        )
        z_pid = z_good_add.get("property_id", "")
        z_prop_added = agent.search_properties(property_id=z_pid)["properties"][0]
        z_edit_bad = listings.update_property_by_agent(
            "Hamza", z_pid, 25000000, 3, 3, 1600, listing_url="https://evilzameen.com/bad"
        )
        z_edit_clear = listings.update_property_by_agent(
            "Hamza", z_pid, 25000000, 3, 3, 1600, listing_url=""
        )
        z_prop_cleared = agent.search_properties(property_id=z_pid)["properties"][0]
        check(
            "Zameen URL allows only https zameen.com on Add & Edit, invalid fails un-cached, and Edit can clear it",
            z_bad_http["status"] == "error"
            and z_bad_domain["status"] == "error"
            and z_good_add["status"] == "success"
            and z_fn(z_prop_added.get("listing_url", "")) is True
            and z_edit_bad["status"] == "error"
            and z_edit_clear["status"] == "success"
            and z_prop_cleared.get("listing_url", "") == ""
            and z_fn(z_prop_cleared.get("listing_url", "")) is False
            and "listing_url=cleared" in listings.PROPERTY_EDITS_LOG.read_text(encoding="utf-8"),
        )

    finally:
        agent.PROPERTIES_CSV = orig_props
        agent.AGENTS_CSV = orig_agents
        agent.AGENT_SLOTS_CSV = orig_slots
        agent.VIEWINGS_CSV = orig_viewings
        agent.STAFF_ALERTS_LOG = orig_alerts
        guards.GUARD_LOG_FILE = orig_guard_log
        listings.LISTINGS_DATA_DIR = orig_data_dir
        listings.PENDING_LISTINGS_CSV = orig_pending
        listings.LISTING_OWNERS_CSV = orig_owners
        listings.UPLOADS_DIR = orig_uploads
        listings.PROPERTY_EDITS_LOG = orig_edits_log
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
