# PROJECT_MAP.md — Prime Time Properties (`property_desk`)

> Generated from actual repository files and AST inspection. No secrets, tokens, passwords, phone numbers, or real customer data are included.

---

## 9. Current Git State
- **Branch:** `dev`
- **Recent checkpoints:** `868e37d` (Part A backend), `2501059` (Part B UI/auth/CI), `cf4200d` (Part C executive Super Admin dashboard), `250d948` (Docs: single-URL `:8501/admin`), `a5427ad` (Part D Super Admin Panel cleanup), `e2ef19a` (Listings Part 1), `f1d7dd7` (Listings Part 2), `d080673` (Hybrid Review Part 1), `9b24c05` (Hybrid Review Part 2), `80e6404` (Buyer Cards Part 1), `1946185` (Buyer Cards Part 2), `68c9784` (Buyer Cards Part 3), `94fb9c7` (Card Flow Fix 1), `9cdf7ea` (Card Flow Fix 2), `3a71c0a` (Agent Property Edit Part 1), `ccfe077` (Agent Property Edit Part 2), `4ec0c44` (Checkpoint a: in-table `Edit` dialog), `6e481a0` (Checkpoint b: agents add properties), `9204224` (Status & Zameen Part 1), `de26ca2` (Status & Zameen Part 2), `216daac` (Card Button Stack), `47f220a` (Flex Card Stretch Part 1), `9f34c72` (Equal-height placeholders + price gap), `03e8b49` (AI usage logging backend), `4f68fed` (AI usage & cost dashboards), plus Staff AI Assistant (`staff_assistant.py`, `ai_usage.py` assistant split, `admin.py` floating bottom-right widget & AI Assistant usage sections, `test_staff_assistant.py`)
- **Remote:** `https://github.com/saadbinwasi/AI-Agent-Real-Estate.git`

---

## 1. Folder Structure & File Purposes

### Core Application & Server Files
- `app.py` — Streamlit Customer Web App (`:8501`): bilingual (English & Roman Urdu) Gemini chat, Rule 4 confirmation cards, double-click button locking, durable session resume, and in-container `desk_server.py --stdio` MCP launcher.
- `admin.py` — Streamlit Agent & Super Admin Console (served on `:8501/admin` via `pages/admin.py`): Owner Super Admin panel (`Owner (Super Admin)`) + per-agent password login, area-scoped `Upcoming bookings`, `Conversations` (with per-chat token & Estimated cost badges), `Follow-ups`, `Slots`, `Weekly schedule`, `My properties`, `Pending Listings`, `AI Usage`, and `Notifications`.
- `pages/admin.py` — Single-URL `/admin` wrapper (sets `TZ="Asia/Karachi"` and runs `admin.py` via `runpy.run_path`).
- `agent.py` — Core deterministic business logic & CSV data layer (properties, slots, bookings, cancellations, reschedules, `dry_run` pre-checks).
- `listings.py` — Owner property submission queue (`listings_data/pending_listings.csv`), isolated owner PII store (`listings_data/listing_owners.csv`), Pillow EXIF-stripping + 1600px/800px image pipeline (`uploads/<listing_id>/` and `uploads/<property_id>/`), `durable.run_once` submit/approve/reject workflows, and area-checked agent property editing (`update_property_by_agent` + `property_edits.log`).
- `brain.py` — Gemini function declarations, system prompt + 14-day calendar builder, retry/backoff (`call_gemini_with_retry`), reply cleaner, and CLI chat runner (`run_chat`).
- `desk_server.py` — FastMCP server exposing 7 customer tools (`--http` Streamable HTTP with Bearer auth, `--stdio` in-app mode) and 2 staff-only tools (`--role staff --admin-key`).
- `desk_client.py` — Interactive/demo MCP client for probing HTTP customer door and stdio staff door.
- `slack_bot.py` — Slack Bolt Socket Mode bot (`SlackDeskBot`) connecting to `desk_server.py` over Streamable HTTP MCP, with pre-confirmation checks, `YES`/`NO` confirmation, 48h history reload, and event deduplication.

### Security, Durability, RAG, Memory & Follow-ups
- `guards.py` — 6-layer guardrails: rate limits, daily cap, per-user identity binding, 3-miss lockout, prompt-injection detection, and PII/secret redaction.
- `durable.py` — Atomic JSON state store (`state/`), `run_once` idempotency keys, `claim_key`, crash-test hooks, and Streamlit web session/checkpoint persistence.
- `rag.py` — Keyword FAQ search over `property_docs/*.md` (`## ` chunks) with prompt-injection line fencing (`fence_untrusted`).
- `rag_hybrid.py` — Hybrid keyword + Gemini vector embedding search (Reciprocal Rank Fusion) with `.embeddings.json` cache and keyword fallback.
- `customer_memory.py` — Privacy-filtered Slack user preference profiles in `state/` (90-day TTL, SHA-256 do-not-contact tracking, `"Forget me"` erasure).
- `chat_log.py` — Saves/loads per-conversation JSON files in `chat_logs/` and computes area tags.
- `followups.py` — Shared follow-up eligibility rules (6h inactivity), quiet hours (`08:00–22:00`), queue storage (`followups.csv`), sanitization, and audit logging (`followup_log.csv`).
- `followup_worker.py` — Background worker (`--once` or 5-minute loop) that drafts follow-ups with Gemini and delivers approved Slack follow-ups via DM.
- `staff_assistant.py` — Pure read-only "Prime Time AI Assistant" backend for logged-in Agent Console staff (`role` & `agent_name` from server session, zero write/indirect-write I/O, strict multi-area chat isolation for agents, prompt-injection fencing, conditional owner phone exposure for Super Admin only, and persistent per-user daily quota).
- `ai_usage.py` & `ai_pricing.json` — Central Gemini API model rates (`gemini-3.1-flash-lite`, `gemini-embedding-001` + fallback `usd_to_pkr`), file-locked (`RLock` + `fcntl.flock`) metadata logger to gitignored `ai_usage_log.jsonl`, unknown-token handling for embeddings, and single-owner chat attribution (`"Unassigned / Shared"` for shared/uncovered chats).

### Packaging, Config, Docs & Utilities
- `pyproject.toml`, `uv.lock`, `.python-version` (`3.14`) — Dependency specification and lockfile.
- `.streamlit/config.toml` — Light theme, minimal toolbar, `showSidebarNavigation = false`, `headless = true`.
- `Dockerfile`, `docker-compose.yml`, `.dockerignore` — Local 3-service synced stack (`desk-mcp`, `desk-web`, `desk-slack`).
- `.github/workflows/ci-cd.yml` — GitHub Actions syntax + offline test suite on `dev`/`main` and OpenSSH EC2 deploy on `main`.
- `README_SERVER.md` — Server documentation.
- `assets/logo.png`, `assets/photos_coming_soon.png` — Brand logo and 4:3 `"Photos coming soon"` cover placeholder used in `app.py` and `admin.py`.
- `property_docs/faqs.md`, `property_docs/.embeddings.json`, `faq.csv` — FAQ source and cached embeddings.
- `add_faq_to_server.py`, `make_faqs_md.py` — One-off helper scripts to build/wire FAQ markdown and tools.

### Test & Lab Scripts
- `guard_lab.py` — 23-attack + 16-legit message security suite (`--all`).
- `test_deploy_ready.py` — Offline deployment & `.gitignore` readiness checks.
- `test_ux_confirm_resume.py` — Offline tests for Web checkpoints, double-click/idempotency, Slack `YES`/`NO`, and `dry_run` pre-checks.
- `test_durable.py` — Offline tests for `run_once`, follow-up crash recovery, and Slack event/history durability.
- `test_memory.py` — Offline tests for Slack preference memory, 90-day expiry, and `"Forget me"`.
- `test_followups.py` — Offline tests for 6h follow-up eligibility, quiet hours, Slack delivery, and opt-outs.
- `test_chat_areas.py` — Offline tests for area-scoped chat visibility in `admin.py`.
- `test_schedule_sync.py` — Offline tests for `ensure_slots()` schedule synchronization.
- `test_super_admin.py` — Offline tests for active-agent filtering, `add_agent`/`update_agent` validation, safe deactivation/reassignment, and hidden deactivated slots.
- `test_listings.py` — Offline tests for owner property submission, EXIF-stripping/resize, validation, `durable.run_once` idempotency, PII isolation, approval/rejection, and missing-photo safe fallback.
- `test_desk_server.py` — Live HTTP + stdio MCP server integration tests.
- `test_rag.py`, `test_rag_hybrid.py` — Offline tests for keyword & hybrid FAQ search.
- `test_retry.py` — Offline tests for `call_gemini_with_retry`.
- `test_ai_usage.py` — Offline tests for `ai_usage.py`, `ai_pricing.json`, thinking+cached token logging, missing embedding tokens (`unknown`), unknown model rates (`cost unknown`), fail-safe logging, and single-owner vs `"Unassigned / Shared"` attribution.
- `test_staff_assistant.py` — Offline tests for read-only `staff_assistant.py` (per-tool SHA-256 zero-write verification, cross-agent & multi-area chat isolation, cancel/book refusal, prompt-injection & secret scrubbing, Super Admin conditional phone access, daily quota, and zero double-counting usage split).
- `test_tools.py` — Tool-calling evaluation runner against `tool_tests.csv`.

---

## 2. Python Files: Functions, I/O, and Callers

### `agent.py`
- `format_viewing_time(dt)` — Formats `datetime` to `'Mon 23 Nov 2026 - 4:00 PM'`. Called by `agent.py`.
- `make_property_name(prop)` — Formats `'Area - N Bed Type (Listing)'`. Called by `agent.py`.
- `validate_viewing_time(viewing_time)` — Validates `YYYY-MM-DD HH:MM`, future time, and 10:00–18:00 hours. Called by `_book_viewing_unguarded`, `reschedule_viewing`.
- `load_properties()` / `save_properties(properties)` — Reads/writes `properties.csv`. Called by `agent.py`, `app.py`, `admin.py`, `desk_server.py`, `followups.py`.
- `notify_staff(text)` — Appends timestamped alert line to `staff_alerts.log`. Called by `agent.py`.
- `generate_booking_id(existing_ids)` — Generates unique `PT-XXXXXX` ID. Called by `load_viewings`, `append_viewing`.
- `load_viewings()` — Reads `viewings.csv` (backfills missing `booking_id` if needed). Called by `agent.py`, `app.py`, `followups.py`.
- `update_viewings_status(customer_name, booking_id, old_status, new_status)` — Updates matching row status in `viewings.csv`. Called by `cancel_viewing`.
- `log_viewing_event(event, customer_name, property_id, property_name, viewing_time, agent_name, details, booking_id)` — Appends audit row to `viewings_log.csv`. Called by `agent.py`.
- `reschedule_viewings_row(customer_name, booking_id, new_viewing_time, new_agent)` — Updates `viewing_time` and `agent_name` in place in `viewings.csv`. Called by `reschedule_viewing`.
- `append_viewing(...)` — Appends booked row to `viewings.csv` and logs event. Called by `_book_viewing_unguarded`, `reschedule_viewing`.
- `load_agents()` / `save_agents(agents)` / `is_agent_active(agent_row)` / `active_agent_names()` — Reads/writes `agents.csv` (with optional `active` column, default `"true"`) and filters active agents.
- `_validate_agent_payload(areas, schedule)` / `add_agent(agent_name, areas, schedule, active=True)` / `update_agent(agent_name, areas, schedule)` — Validates non-empty areas and Mon–Sun schedules (`"off"` or 24h `HH:MM-HH:MM` with `end > start`); `add_agent` rejects duplicate names case-insensitively.
- `deactivate_agent_safely(agent_name)` / `activate_agent(agent_name)` — Auto-reassigns upcoming bookings if active replacements exist (blocking deactivation if any booking has no free replacement), toggles `active`, and syncs slots/logs.
- `load_slots()` / `save_slots(slots)` — Reads/writes `agent_slots.csv`. Called by `agent.py`, `app.py`, `admin.py`, `followups.py`.
- `agent_for_area(area)` / `agents_for_area(area)` — Returns first / all **active** agents covering `area`. Called by `agent.py`, `admin.py`.
- `combined_free_slots_for_area(area, date)` / `format_slot_label(time_str)` / `free_slots_for(agent, date)` — Computes/formats free hourly slots. Called by `agent.py`, `app.py`.
- `_working_hour_range(sched)` / `ensure_slots(days_ahead)` — Parses `HH:MM-HH:MM` and generates/syncs unbooked slots in `agent_slots.csv`. Called by `agent.py`, `app.py`, `admin.py`.
- `build_slot_error(requested_time, reason, date_str, area)` — Returns standardized unavailable-slot dict with numbered alternatives. Called by `agent.py`.
- `search_properties(area, type, listing, max_budget, property_id, **kwargs)` — Searches available properties in `properties.csv`. Called by `brain.py`, `app.py`, `desk_server.py`.
- `_book_viewing_unguarded(customer_name, property_id, viewing_time, dry_run, **kwargs)` / `book_viewing(..., dry_run=False)` — Validates & books (or returns `needs_confirmation` on `dry_run=True`); uses `durable.run_once` on writes. Called by `brain.py`, `app.py`, `desk_server.py`.
- `find_free_slots(property_id, date, **kwargs)` — Returns free slot labels for property/date. Called by `brain.py`, `app.py`, `desk_server.py`.
- `_find_future_booking_slot(clean_name, clean_bid, slots)` — Matches active row in `viewings.csv` + future booked slot in `agent_slots.csv`. Called by `cancel_viewing`, `reschedule_viewing`.
- `cancel_viewing(customer_name, booking_id, dry_run=False, **kwargs)` — Validates/cancels booking (`needs_confirmation` on `dry_run=True`; `durable.run_once` on write). Called by `brain.py`, `app.py`, `desk_server.py`.
- `reschedule_viewing(customer_name, booking_id, new_time, different_agent=False, dry_run=False, **kwargs)` — Validates/moves booking (`needs_confirmation` on `dry_run=True`; `durable.run_once` on write). Called by `brain.py`, `app.py`, `desk_server.py`.
- `find_existing_booking(customer_name, property_id)` — Duplicate-booking check on `agent_slots.csv`. Called by `book_viewing`.
- `find_my_bookings(customer_name, **kwargs)` — Read-only lookup of customer's future booked slots. Called by `brain.py`, `app.py`, `desk_server.py`.

### `brain.py`
- `build_calendar(now)` — Builds 14-day calendar string. Called by `build_system_instruction`.
- `build_system_instruction(now, include_faq, allow_owner_listing)` — Builds full system prompt + rules (enables `OWNER_LISTING_WEB_RULE` only when `allow_owner_listing=True` in `app.py`). Called by `app.py`, `slack_bot.py`, `brain.py`.
- `clean_reply(text)` — Strips markdown formatting from replies. Called by `app.py`, `slack_bot.py`, `brain.py`.
- `format_tool_result(tool_name, result)` — One-line tool summary. Called by `app.py`, `brain.py`.
- `is_connection_error(exc)` — Detects transient network errors. Called by `call_gemini_with_retry`, `app.py`, `slack_bot.py`.
- `call_gemini_with_retry(client, model, contents, config, max_retries, initial_delay, usage_source, usage_chat_id)` — Retries Gemini API calls with backoff and logs token usage safely via `ai_usage.log_gemini_usage`. Called by `app.py`, `slack_bot.py`, `followup_worker.py`, `brain.py`.
- `process_customer_message(...)` / `run_chat()` — CLI 5-turn Gemini loop and interactive terminal entrypoint.

### `app.py`
- `_start_stdio_mcp_server()` / `get_stdio_mcp_status()` — `@st.cache_resource` helper starting `desk_server.py --stdio` inside live Streamlit containers.
- `format_links_markdown(text)`, `format_time_12h(time_str)`, `format_date_readable(date_str)`, `format_viewing_readable(value)` — Display formatters.
- `get_properties_df()`, `get_viewings_df()`, `get_free_slots_data(date_str)` — Read-only UI table helpers.
- `_rebuild_search_tool_result(args, t_status, t_summary)` / `_rebuild_messages_and_contents(saved_chat)` — Restores UI messages, `search_properties` card payloads, `"List My Property"` intent flag, and Gemini `Content` turns from `chat_logs/*.json` across page refresh.
- `_is_owner_listing_turn(user_text, assistant_text, tools)`, `_recent_user_uses_roman_urdu(messages)`, `_collect_buyer_cards(msg)`, `_is_explicit_reshow_request(user_text)`, `_message_should_show_cards(messages, idx)`, `_is_change_of_mind_message(user_text)`, `_derive_card_booking_state(messages, pending_action, card_selection, viewings_by_bid)` (`card_selections` persisted via `durable`), `_is_valid_zameen_url(url)`, `_resolve_property_media(prop)`, `_read_image_data_uri(file_path)`, `_render_single_buyer_card(prop, msg_idx, lock_state)` (flex equal-height `stColumn`/`stLayoutWrapper`/`stVerticalBlock` stretching, bottom-pushed `.pt-zameen-wrap`, stacked full-width `"Book a Viewing"`/`"Selected"` above `"View Photos"` with hidden non-clickable structural placeholders `view_photos_placeholder_` / `.pt-zameen-placeholder` for missing optional elements and no-ellipsis CSS), `_render_buyer_cards_for_message(msg, msg_idx, lock_state)`, `_clear_gallery_dialog()`, `_step_gallery_idx()`, `_set_gallery_idx()`, `_toggle_gallery_fullscreen()`, `_render_photo_gallery_dialog()`, `render_list_property_form()` — Owner listing button/form (`no_active_agent` check, input retention, PII isolation), `_message_should_show_cards` + `_derive_card_booking_state` (renders cards only on search replies/explicit re-show, disables `"Book a Viewing"` & labels chosen card `"Selected"` across reruns/refresh until cancel/failure/change-of-mind/same-property `cancel_viewing`/new search), horizontal 3-card equal-height carousel (`1200px` desktop card row, `4:3` `object-fit: cover` cover, `assets/photos_coming_soon.png` placeholder, `View on Zameen.com ↗`, mobile full-width stack), and lazy `st.dialog` gallery popup with fullscreen toggle.
- `_stable_action_key(chat_id, name, args)`, `_serialize_pending_checkpoint(...)`, `_deserialize_pending_action(checkpoint, chat_id)` — Crash-safe Rule 4 checkpoint serialization.
- `_execute_ui_action_once(...)` — Runs Confirm/Cancel at most once via `durable.run_once(f"ui:{action_key}")`.
- `persist_chat()` — Saves `chat_logs/<chat_id>.json` and `durable.save_web_session(...)`.
- `fill_search_bar(prompt_text)`, `get_agent_config()`, `set_status(text)`, `status_for_tool(name, args)`, `render_action_card(msg)`, `render_booking_confirmed(msg)`, `describe_pending_action(name, args)`, `_short(text, limit)`, `describe_tool_for_display(t)` — UI state and card renderers.
- `run_agent_turn(user_prompt, override_tool_result)` — 5-turn Gemini loop with `guards.check_input`, `guards.check_identity`, `dry_run=True` pre-check, Rule 4 pause, and `guards.filter_output`.

### `admin.py` & `pages/admin.py`
- `pages/admin.py` — Sets `TZ="Asia/Karachi"` and runs `admin.py` via `runpy.run_path`.
- `admin.py` helpers: `fmt_time`, `fmt_date`, `is_off`, `fmt_hours`, `hours_count`, `env_key`, `_get_owner_password`, `_load_agent_auth`, `_save_agent_password`, `_verify_agent_password`, `covers`, `slot_datetime`, `load_log` (`viewings_log.csv`), `load_seen`/`save_seen` (`admin_seen.json`), `load_chat_seen`/`save_chat_seen` (`admin_chats_seen.json`), `empty_box`, `chat_state`, `chat_title`, `short_time`, `rich_text`, `_load_property_areas_map`, `_agent_areas_text`, `load_visible_chats`, `open_chat`, `render_chat_card` (shows per-chat token + Estimated/`cost unknown` badge), `render_transcript`, `render_conversations`, `open_followup`, `render_followups`, `render_login` (uses `hmac.compare_digest` + 60s lockout, blocks deactivated agents), `_rate_attribution_line`, `_render_agent_ai_usage_tab` (customer chat stats + separate `"AI Assistant Usage"` section), `_render_super_admin_ai_usage_tab` (combined Chat + AI Assistant totals without double-counting, separate `"AI Assistant Usage"` table with `"Super Admin"` row, month filter & manual/auto USD-PKR override), `_clear_staff_ai_session`, `_close_staff_ai_widget`, `_open_staff_ai_widget`, `_toggle_staff_ai_widget`, `_clear_staff_ai_chat`, `_staff_ai_suggested_questions`, `_queue_staff_ai_question`, `_render_staff_ai_widget` (floating bottom-right 60px round full-bleed logo launcher `.st-key-staff_ai_fab` + compact fixed flex panel `.st-key-staff_ai_panel` with `.st-key-staff_ai_header` padded gold border, `.pt-staff-thread` 14px bubble flex container & `.st-key-staff_ai_msgs` 12px flex gap & non-shrinking scrollable wrapping bubbles, `.st-key-staff_ai_chips` empty-state greeting + 3 role-scoped pill suggestions, two-step `"Typing..."` state locking input/Send/Clear/chips until `try/finally` completion, `.st-key-staff_ai_input_bar`, `LOGO_URI`, outside `@st.fragment`, cleared on logout, never on login), `_render_pending_listing_cards` (shared review card renderer with optional `"No active agent"` badge & pre-approval warning), `render_super_admin_panel` (Owner-only 6 tabs including agency-wide `Pending Listings`, deactivation orphan notice, and `AI Usage`), `render_dashboard` (area-scoped agent tabs including native `My properties` row table with `"Add Property"`/`Edit` `st.dialog`s, in-area `Pending Listings`, and agent-scoped `AI Usage`), `stat`.

### `desk_server.py` & `desk_client.py`
- `desk_server.py`:
  - Security/validation: `_prefix_contract`, `_internal_error`, `_filter_result_strings`, `_validate_text_args`, `_check_global_write_cap` (30 writes/min), `_sanitize_agent_result`, `_wrap_for_door`, `_BearerAuthMiddleware`.
  - Customer tools: `desk_search_properties`, `desk_find_free_slots`, `desk_book_viewing(..., dry_run=False)`, `desk_find_my_bookings`, `desk_cancel_viewing(..., dry_run=False)`, `desk_reschedule_viewing(..., dry_run=False)`, `desk_search_faq`.
  - Staff-only tools (`--role staff --admin-key`): `desk_set_property_status`, `desk_staff_overview`.
  - Entrypoints: `_get_http_host_port`, `create_server`, `_build_http_app`, `_run_staff_door`, `_run_customer_door`, `parse_args`, `main` (`--http`, `--stdio`, `--role staff`).
- `desk_client.py`: `_flatten_exception_text`, `_extract_tool_text`, `_call_and_print`, `run_http_demo`, `run_staff_demo`, `parse_args`, `main`.

### `slack_bot.py`
- Helpers: `_describe_pending_slack_action`, `_format_confirmed_slack_reply`, `_flatten_exception_text`, `_json_schema_to_gemini_schema`, `_mcp_tool_to_declaration`, `_extract_mcp_result`, `_fetch_mcp_tools_async`, `_call_mcp_tool_async`, `_trim_history`, `_extract_gemini_text`, `_strip_bot_mention`, `_is_bot_event`, `_build_slack_app`, `main`.
- `SlackDeskBot`: `__init__`, `_load_persisted_state`, `_persist_conv_state`, `_get_lock`, `_record_and_save_slack_chat`, `mark_event_seen`, `_execute_confirmed_pending_action`, `handle_user_message` (runs `guards.check_identity` + `dry_run=True` MCP pre-check before staging `YES`/`NO`).

### `guards.py`, `durable.py`, `chat_log.py`, `customer_memory.py`
- `guards.py`: `_guard_enabled`, `reset_state`, `_digits_to_ascii`, `normalize`, `check_input` (length, rate limit, daily cap, prompt injection), `_load_linked_customers`/`_save_linked_customers` (`linked_customers.json`), `note_booking`, `is_locked_out`, `check_identity`, `note_tool_result`, `_allowed_phone_digits`, `_is_pakistani_phone_digits`, `_is_card_run`, `redact`, `_scrub_secrets_and_internals`, `_url_domain`, `safe_output`, `filter_output`, `log_event` (`guard_log.csv`).
- `durable.py`: `state_dir`, `_bucket_path`, `_read_bucket_unlocked`, `_write_bucket_unlocked`, `save_state`, `load_state`, `clear_state`, `_prune_expired_unlocked`, `run_once`, `claim_key`, `is_claimed`, `maybe_crash`, `save_web_session`, `load_web_session`, `save_web_checkpoint`, `load_web_checkpoint` (all under `state/*.json`).
- `chat_log.py`: `new_chat_id`, `_clean_tools`, `_load_property_area_map`, `_append_unique_area`, `chat_areas`, `save_chat`, `load_chats`, `load_chat` (reads/writes `chat_logs/<chat_id>.json`).
- `customer_memory.py`: `hash_user_id`, `is_forget_request`, `detect_language_tag`, `is_do_not_contact`, `_is_clean_short_value`, `sanitize_profile_fields`, `_prune_expired_profiles`, `load_profile`, `save_profile_fields`, `update_profile_from_tool`, `format_profile_hint`, `forget_customer` (reads/writes `state/customer_profiles.json`, `state/do_not_contact.json`, `linked_customers.json`, `chat_logs/`).

### `rag.py` & `rag_hybrid.py`
- `rag.py`: `_tokens`, `load_chunks`, `keyword_search`, `fence_untrusted`, `search_faq`. Reads `property_docs/*.md`.
- `rag_hybrid.py`: `_gemini_embed` (logs embedding token usage to `ai_usage` with `is_embedding=True`), `_normalize`, `_dot`, `_key`, `_embed_text`, `_hash`, `_load_index`, `build_index`, `vector_scores`, `_rrf`, `hybrid_search`, `search_faq`. Reads `property_docs/*.md`, reads/writes `property_docs/.embeddings.json`.

### `ai_usage.py`
- Context & logging: `now_karachi`, `format_timestamp`, `usage_context`, `get_usage_staff_user`, `enter_usage_context`, `exit_usage_context`, `extract_usage_tokens` (adds `thoughts_token_count` to `output_tokens`; marks missing embedding token counts as unknown `None`/`tokens_known=False`), `load_pricing_config` (`ai_pricing.json`), `get_model_rates`, `log_gemini_usage` (`RLock` + `fcntl.flock` append to `ai_usage_log.jsonl`, recording `staff_user` when present), `load_usage_records`, `get_tracking_started_at`.
- Exchange rate (USD to PKR): `_fetch_usd_to_pkr_once` (`open.er-api.com/v6/latest/USD`, `timeout=3`), `resolve_usd_to_pkr` (manual override -> today's auto cache -> daily fetch -> stale cache -> `ai_pricing.json` fallback), `set_manual_exchange_rate`, `clear_manual_exchange_rate` (persists to gitignored `ai_exchange_rate.json`).
- Attribution, cost & display helpers: `calculate_record_cost` (returns `"cost unknown"` when rates or tokens are missing), `resolve_chat_owner` / `build_chat_owner_map` (single covering agent vs `"Unassigned / Shared"`), `summarize_chat_usage` / `summarize_agent_usage` / `summarize_super_admin_usage` (customer chats only, `source != "staff_assistant"`), `summarize_staff_assistant_usage` (`source == "staff_assistant"` per-agent + `"Super Admin"` row), `summarize_combined_usage` (chat + assistant with zero double-counting), `format_tokens_display`, `format_cost_display`, `format_chat_usage_badge`.

### `staff_assistant.py`
- Server-scoped read-only engine: `_resolve_scope`, `get_staff_daily_usage`, `_consume_staff_daily_quota` (`durable` bucket `staff_assistant_limits`, called only after privacy, safety, and lock checks pass), `_acquire_staff_inflight_lock` / `_release_staff_inflight_lock` (`RLock` + `fcntl.flock` on `staff_assistant_inflight.json` under `durable.state_dir()`, keyed per user with `STAFF_INFLIGHT_TIMEOUT_SECONDS = 90` stale-lock recovery and guaranteed `finally` release), `_check_other_agent_privacy` (blocks an agent asking about another agent using dynamic `agents.csv` names before Gemini/quota in English or Roman Urdu while preserving same-name customer queries), `_filter_exclusive_agent_chats` (blocks cross-agent multi-area chat leakage), `execute_staff_tool` (`staff_get_upcoming_bookings`, `staff_get_properties`, `staff_get_free_slots`, `staff_get_customers`, `staff_get_appointment_history`, plus Super Admin-only `staff_get_agents_overview`, `staff_get_pending_listings`, `staff_get_business_counts`, `staff_get_ai_usage`), `build_staff_system_instruction`, `_check_staff_input_safe`, `_filter_staff_reply`, `run_staff_assistant_turn`.

### `listings.py`
- Validation & image processing: `_validate_core_property_fields` + `validate_listing_payload` (`0` bathrooms allowed only for `plot`), `validate_zameen_url` (optional; blank clears, non-blank requires `https://` on `zameen.com` or subdomain), `_prepare_clean_image_variants` (JPG/PNG `<= 5 MB`, `Image.verify()`, `exif_transpose`, EXIF strip, `1600px` full + `800px` thumb under `uploads/<listing_id>/` or `uploads/<property_id>/`).
- Direct agent property creation & editing: `add_property_by_agent(...)` (runs active/area permission checks, `_validate_core_property_fields`, `validate_zameen_url`, and optional `0..6` photo validation BEFORE `durable.run_once` so failed submissions are never cached; publishes directly to `properties.csv` as `"available"` with unique `property_id` and photos in `uploads/<property_id>/`, no approval step, logs `action=added` to `property_edits.log`), `find_upcoming_viewings_for_property(property_id)`, `list_property_photo_entries(prop)`, `update_property_by_agent(...)` (re-checks active agent & `area_covers` inside `_locked_decision_section`, validates specs/optional blank fields/`status` `"available"`/`"booked"`/`listing_url`, requires `confirm_booked_with_viewings=True` when marking `"booked"` with upcoming viewings without cancelling them, safe add/remove photos, syncs `pending_listings.csv`, logs status/URL/field edits to `property_edits.log`).
- Area coverage & isolation: `area_covers(areas_text, prop_area)`, `load_pending_listings(status, include_owner)`, `load_pending_listings_for_areas(areas_text, status, include_owner)` (filters pending rows by area FIRST, then attaches owner PII from `listing_owners.csv` ONLY for matched IDs), `find_orphaned_pending_listings(removed_agent_areas)`.
- Concurrency-safe review & submission: `submit_listing` (checks `agent.agents_for_area(area)` and returns `code="no_active_agent"` with zero disk writes if uncovered; protected by `durable.run_once`), `_locked_decision_section` (`threading.RLock` + `fcntl.flock` lock file `.decision.lock`), `approve_listing(listing_id, allowed_areas=None)` and `reject_listing(listing_id, allowed_areas=None)` (re-read CSV inside lock, re-check `status == "pending"` + optional `allowed_areas`, block cross-decisions between sessions, and protect via `durable.run_once`), `get_listing_card_thumb`, `get_listing_gallery_photos`.

### `followups.py` & `followup_worker.py`
- `followups.py`: time/quiet helpers (`get_timezone`, `now_karachi`, `parse_timestamp`, `format_timestamp`, `get_followup_after_hours`, `_parse_hhmm`, `in_quiet_window`, `next_quiet_end`), area/sanitization (`covers_area`, `parse_areas_field`, `sanitize_followup_text`), atomic CSV queue (`_read_queue_unlocked`, `_write_queue_unlocked`, `_append_log_unlocked`, `load_followups`, `generate_followup_id`, `enqueue_draft`, `load_visible_followups`, `approve_followup`, `reject_followup`, `transition_approved_item`), eligibility & recheck (`_load_properties_by_id`, `_load_agent_areas_list`, `extract_shown_property_ids`, `_chat_has_booking`, `customer_has_future_booking`, `is_opt_out_text`, `chat_has_opt_out`, `contact_has_opted_out`, `forget_contact_followups`, `mark_slack_opt_out`, `record_send_failure`, `chat_has_guard_or_ai_error`, `_assistant_showed_options_or_asked`, `_customer_replied_after_draft`, `evaluate_chat_eligibility`, `recheck_before_send`, `get_chat_by_id`). Reads/writes `followups.csv`, `followup_log.csv`.
- `followup_worker.py`: `_format_property_facts`, `_format_chat_data`, `generate_draft_with_gemini`, `send_slack_dm`, `run_draft_pass`, `run_send_pass`, `run_once`, `main`.

### Utilities & Tests
- `add_faq_to_server.py` (`patched`, `main`), `make_faqs_md.py` (`main`), `guard_lab.py` (22 funcs), `test_*.py` (offline/integration test runners).

---

## 3. CSV & JSON Data Schemas (No Real Customer Data)

### CSV Files
- `properties.csv`: `property_id, area, type, listing, bedrooms, price_pkr, status, listing_url[, size_sqft, bathrooms, listing_id]` (optional trailing columns for approved owner listings)
- `listings_data/pending_listings.csv` (gitignored): `listing_id, listing, type, area, price_pkr, size_sqft, bedrooms, bathrooms, photo_files, status, created_at, reviewed_at, approved_property_id`
- `listings_data/listing_owners.csv` (gitignored, Super Admin only): `listing_id, owner_name, owner_phone`
- `agents.csv`: `agent_name, areas, Mon, Tue, Wed, Thu, Fri, Sat, Sun[, active]` (`active` defaults to `"true"` when omitted)
- `agent_slots.csv`: `agent_name, date, day, time, status, customer_name, property_id, listing`
- `viewings.csv`: `customer_name, property_id, property_name, viewing_time, booked_at, agent_name, status, booking_id`
- `viewings_log.csv`: `logged_at, event, customer_name, property_id, property_name, viewing_time, agent_name, details`
- `followups.csv`: `followup_id, chat_id, channel, customer_name, contact_ref, areas, created_at, status, draft, final_text, approved_by, approved_at, sent_at, reason`
- `followup_log.csv`: `time, id, status, actor, reason`
- `guard_log.csv`: `time, surface, user_id, guard, action, snippet`
- `faq.csv`: `category, sawal, jawab`
- `tool_tests.csv`: `message, expected_tools, must_not_use`

### JSON Files
- `chat_logs/CH-*.json`: `{chat_id, channel, contact_ref, customer_name, started_at, last_activity, properties, areas, had_error, guard_blocked, opted_out, messages[], actions[]}`
- `admin_chats_seen.json`: `{agent_name: {chat_id: seen_msg_count}}`
- `admin_seen.json`: `{agent_name: last_seen_timestamp}`
- `linked_customers.json`: `{user_id: [customer_names...]}`
- `property_docs/.embeddings.json`: `{chunk_key: {hash, vector[]}}` (or metadata keys)
- `state/*.json` (`durable.py` / `customer_memory.py`): bucket dicts keyed by ID (`web_sessions`, `card_selections`, `slack_conversations`, `slack_seen_events`, `customer_profiles`, `do_not_contact`, `run_once` keys, `claims`).

---

## 4. Main Flows (Step by Step)

1. **Web Chat (`app.py`):** User prompt → `guards.check_input` → appended to `gemini_contents` → up to 5 turns calling `call_gemini_with_retry` → read-only tools execute immediately; mutating tools trigger pre-check → `guards.filter_output` → `persist_chat()` saves `chat_logs/` & `state/web_sessions.json`.
2. **Booking (`app.py` & `slack_bot.py`):** Gemini calls `book_viewing` / `desk_book_viewing` → `guards.check_identity` → **`dry_run=True` pre-check** (checks name, property `available`, time 10:00–18:00 future on-the-hour, no duplicate `find_existing_booking`, free covering agent slot). If invalid/busy → returns error + free slots to Gemini with **no confirmation UI**. If `needs_confirmation` → stages Confirm card (`app.py`) or `YES`/`NO` (`slack_bot.py`). On Confirm/`YES` → `durable.run_once` executes write (`dry_run=False`), saves `agent_slots.csv`, `viewings.csv`, `viewings_log.csv`, `staff_alerts.log`, calls `guards.note_booking`, and resumes Gemini reply.
3. **Reschedule:** Gemini calls `reschedule_viewing` / `desk_reschedule_viewing` → `guards.check_identity` → `dry_run=True` checks `_find_future_booking_slot(name, booking_id)` + `new_time` + free target slot (same or `different_agent`) → on Confirm/`YES` moves slot atomically (`target_slot` booked first, `old_slot` freed) and updates `viewings.csv` in place.
4. **Cancel:** Gemini calls `cancel_viewing` / `desk_cancel_viewing` → `guards.check_identity` → `dry_run=True` verifies `_find_future_booking_slot(name, booking_id)` → on Confirm/`YES` frees slot and marks `viewings.csv` row `cancelled`.
5. **Admin Login (`admin.py` / `pages/admin.py`):** Agent selects name and enters password → compared against `os.getenv("ADMIN_PASS_<AGENT>")` with `hmac.compare_digest` (3 wrong tries lock login for 60s) → loads area-filtered bookings, chats, follow-ups, slots, and notifications.
6. **Follow-Up (`followup_worker.py` + `followups.py` + `admin.py`):** Every 5 min (`--once` or loop), `run_draft_pass` checks chats inactive `>= 6h` with shown properties, no booking, no opt-out, no guard/AI error → drafts via Gemini → saves `pending_approval` in `followups.csv`. Agent reviews/approves in `admin.py` → `run_send_pass` checks quiet window (`08:00–22:00`), 24h expiry, and rechecks silence/booking/property status → sends Slack DM idempotently via `durable.claim_key`.
7. **Slack (`slack_bot.py`):** Bolt Socket Mode receives `@mention` or DM → deduplicates via `mark_event_seen` → handles `"Forget me"` (`customer_memory.forget_customer`) or `YES`/`NO` pending confirmation → otherwise loads `customer_memory` hint + 48h history → runs 5-turn Gemini + MCP HTTP tool loop → filters output & persists state.
8. **MCP (`desk_server.py`):** `--http` serves Starlette StreamableHTTP protected by `_BearerAuthMiddleware` (`DESK_SERVER_TOKEN`) and 30/min write cap; `--stdio` serves customer-only stdio inside Streamlit Cloud (`app.py`); `--role staff --admin-key` exposes staff tools over stdio.

---

## 5. Environment Variable Names Only
- `GEMINI_API_KEY`
- `SLACK_BOT_TOKEN`
- `SLACK_APP_TOKEN`
- `DESK_SERVER_TOKEN`
- `DESK_ADMIN_KEY`
- `DESK_HOST`
- `DESK_PORT`
- `DESK_SERVER_URL`
- `SUPER_ADMIN_PASS` / `ADMIN_PASS_OWNER`
- `ADMIN_PASS_<AGENT>` (e.g., `ADMIN_PASS_HAMZA`, `ADMIN_PASS_SAAD`, `ADMIN_PASS_AYESHA`)
- `TZ`
- `DESK_GUARDS`
- `DURABLE_STATE_DIR`
- `DURABLE_CRASH_AT`
- `FOLLOWUP_AFTER_HOURS`
- `FOLLOWUP_QUIET`
- `RAG_EMBED_MODEL`
- `RAG_NO_EMBEDDINGS`
- `RAG_VECTOR_MIN`

---

## 6. Business Rules & Guards
- **Viewing hours:** 10:00 AM – 6:00 PM start (`10:00`–`18:00`), 1-hour on-the-hour slots, future dates only, 14-day rolling calendar built in Python.
- **One booking per customer per property:** `find_existing_booking` blocks duplicate bookings and prompts reschedule instead.
- **Privacy:** Agent names are never revealed before a booking is confirmed (`brain.py` + `agent.py`).
- **Rule 4 & Double-Click/Idempotency:** All mutating actions require explicit Confirm/`YES` after `dry_run=True` pre-check, UI buttons lock during submit, and `durable.run_once` prevents duplicate writes.
- **6-Layer Guards (`guards.py`):** Input normalization, per-user rate limit & daily cap, prompt-injection block (English + Roman Urdu), per-user identity binding (`linked_customers.json`), 3-miss lockout on management tools, and `safe_output` + `redact` (phone/CNIC/card/email/token/path stripping).

---

## 7. How to Run, Test & Deploy
- **Local (`uv`):**
  - Customer Web & Admin (`/admin`): `uv run streamlit run app.py --server.port 8501` (`http://localhost:8501` and `http://localhost:8501/admin`)
  - MCP HTTP Server: `uv run python desk_server.py --http`
  - Slack Bot: `uv run python slack_bot.py`
  - Follow-up Worker: `uv run python followup_worker.py` (or `--once`)
- **Local Docker (3 synced services):** `docker compose up --build` (`desk-mcp`, `desk-web` with `/admin`, `desk-slack`) and `docker compose down`.
- **Offline Tests:** `uv run python test_listings.py`, `test_super_admin.py`, `test_deploy_ready.py`, `test_ux_confirm_resume.py`, `test_durable.py`, `test_memory.py`, `test_followups.py`, `test_chat_areas.py`, `test_schedule_sync.py`, `test_rag.py`, `test_rag_hybrid.py`, `test_retry.py`, `guard_lab.py --all`, `test_desk_server.py`.
- **Deploy:**
  - **Streamlit Community Cloud:** Main file `app.py`, `/admin` via `pages/admin.py`, in-app `desk_server.py --stdio`.
  - **AWS EC2 + CI/CD:** `.github/workflows/ci-cd.yml` runs offline tests on `dev`/`main` and deploys to EC2 over SSH on `main`.

---

## 8. Known Limitations & TODOs
- **CSV storage:** Uses local CSV/JSON files (`viewings.csv`, `agent_slots.csv`, `chat_logs/`); Streamlit Community Cloud resets container disk on sleep/redeploy (AWS EC2 or Docker persists data).
- **WhatsApp & Calendar:** No WhatsApp Cloud API channel or two-way Google Calendar sync yet.
- **Super Admin UI implemented in `admin.py`:** Owner can view all agents, add/edit agents, and safely deactivate/reactivate agents; newly added agents also store a fallback hash in gitignored `agent_auth.json` alongside an `ADMIN_PASS_<NAME>` snippet for `.env` / Secrets.
- **Pre-existing `test_schedule_sync.py` sensitivity:** Can fail locally if `agent_slots.csv` already has a real booking on the upcoming Sunday slot asserted by the test.
- **`test_memory.py`:** `unknown` if any other edge cases exist beyond the updated `dry_run` + `YES` flow (passes `7/7` offline).
