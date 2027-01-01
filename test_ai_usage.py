"""Offline tests for ai_usage.py, ai_pricing.json, and Gemini call-site hooks.

Runs exclusively against temporary copies/paths with fake Gemini responses and
verifies real CSV/log/json/chat_logs files remain unchanged via SHA-256.
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import agent
import ai_usage
import brain
import chat_log
import followup_worker
import rag_hybrid

BASE_DIR = Path(__file__).resolve().parent
TZ = ZoneInfo("Asia/Karachi")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_real_files() -> Dict[Path, str]:
    files: List[Path] = [
        BASE_DIR / "properties.csv",
        BASE_DIR / "agents.csv",
        BASE_DIR / "agent_slots.csv",
        BASE_DIR / "viewings.csv",
        BASE_DIR / "viewings_log.csv",
        BASE_DIR / "staff_alerts.log",
        BASE_DIR / "guard_log.csv",
        BASE_DIR / "admin_chats_seen.json",
        BASE_DIR / "followups.csv",
        BASE_DIR / "followup_log.csv",
        BASE_DIR / "ai_usage_log.jsonl",
        BASE_DIR / "ai_exchange_rate.json",
    ]
    real_chat_dir = BASE_DIR / "chat_logs"
    if real_chat_dir.exists():
        files.extend(sorted(real_chat_dir.glob("*")))
    return {p: _sha256_file(p) for p in files if p.is_file()}


class _FakeError503(Exception):
    def __init__(self, msg: str = "503 UNAVAILABLE"):
        super().__init__(msg)
        self.code = 503


class _FakeGenAIResponse:
    def __init__(
        self,
        text: str = "Test reply",
        usage_metadata: Any = None,
        function_calls: Any = None,
    ):
        self.text = text
        self.usage_metadata = usage_metadata
        self.function_calls = function_calls or []
        part = SimpleNamespace(text=text, function_call=None)
        self.candidates = [SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))]


class _FakeEmbedResponse:
    def __init__(self, vectors: List[List[float]], usage_metadata: Any = None):
        self.embeddings = [SimpleNamespace(values=v) for v in vectors]
        self.usage_metadata = usage_metadata


def main() -> int:
    before_hashes = _snapshot_real_files()
    results: List[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" ({detail})" if detail else ""))

    orig_log = ai_usage.AI_USAGE_LOG
    orig_pricing = ai_usage.AI_PRICING_PATH
    orig_rate = ai_usage.AI_EXCHANGE_RATE_PATH
    orig_chat_dir = chat_log.CHAT_DIR
    orig_agents_csv = agent.AGENTS_CSV
    orig_props_csv = agent.PROPERTIES_CSV

    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tmp_log = tmp / "ai_usage_log.jsonl"
            tmp_rate = tmp / "ai_exchange_rate.json"
            tmp_chats = tmp / "chat_logs"
            tmp_chats.mkdir()
            tmp_agents = tmp / "agents.csv"
            tmp_props = tmp / "properties.csv"

            tmp_agents.write_text(
                "agent_name,areas,Mon,Tue,Wed,Thu,Fri,Sat,Sun,active\n"
                "Hamza,Clifton; DHA Phase 6,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,off,true\n"
                "Saad,Gulshan-e-Iqbal,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,10:00-19:00,off,true\n",
                encoding="utf-8",
            )
            tmp_props.write_text(
                "property_id,area,type,listing,bedrooms,price_pkr,status,listing_url\n"
                "109,Clifton,flat,rent,3,220000,available,\n"
                "201,Gulshan-e-Iqbal,flat,rent,2,95000,available,\n",
                encoding="utf-8",
            )

            ai_usage.AI_USAGE_LOG = tmp_log
            ai_usage.AI_EXCHANGE_RATE_PATH = tmp_rate
            chat_log.CHAT_DIR = tmp_chats
            agent.AGENTS_CSV = tmp_agents
            agent.PROPERTIES_CSV = tmp_props

            # 1. Config, pricing URL & gitignore / dockerignore checks
            cfg = ai_usage.load_pricing_config()
            models = cfg.get("models") or {}
            git_ign = subprocess.run(["git", "check-ignore", "-q", "ai_usage_log.jsonl"], cwd=BASE_DIR)
            docker_ign = (BASE_DIR / ".dockerignore").read_text(encoding="utf-8")
            check(
                "ai_pricing.json matches codebase models + pricing_url + gitignore/dockerignore",
                set(models.keys()) == {"gemini-3.1-flash-lite", "gemini-embedding-001"}
                and cfg.get("pricing_url") == "https://ai.google.dev/gemini-api/docs/pricing"
                and float(cfg.get("usd_to_pkr") or 0) > 0
                and git_ign.returncode == 0
                and "ai_usage_log.jsonl" in docker_ign,
            )

            # 2. usage_metadata extraction (thinking tokens added to output + cached tokens) & retry logging
            attempts = {"n": 0}

            class _RetryModels:
                def generate_content(self, **_kwargs: Any) -> Any:
                    attempts["n"] += 1
                    if attempts["n"] == 1:
                        raise _FakeError503("503 UNAVAILABLE")
                    return _FakeGenAIResponse(
                        text="Clifton flat available for secret prompt check.",
                        usage_metadata=SimpleNamespace(
                            prompt_token_count=1000,
                            candidates_token_count=200,
                            thoughts_token_count=300,
                            cached_content_token_count=400,
                            total_token_count=1500,
                        ),
                    )

            fake_client = SimpleNamespace(models=_RetryModels())
            orig_sleep = brain.time.sleep
            brain.time.sleep = lambda _s: None
            try:
                _resp = brain.call_gemini_with_retry(
                    fake_client,
                    "gemini-3.1-flash-lite",
                    [],
                    SimpleNamespace(),
                    usage_source="web_chat",
                    usage_chat_id="CH-TEST1",
                )
            finally:
                brain.time.sleep = orig_sleep

            rows_after_retry = ai_usage.load_usage_records()
            secret_ok = "secret prompt check" not in tmp_log.read_text(encoding="utf-8")
            expected_usd = ((1000 - 400) * 0.25 + 400 * 0.025 + (200 + 300) * 1.50) / 1_000_000.0
            cost_check = ai_usage.calculate_record_cost(rows_after_retry[0], cfg) if rows_after_retry else {}
            check(
                "call_gemini_with_retry logs thinking+cached tokens once after retry, no message text",
                len(rows_after_retry) == 1
                and rows_after_retry[0]["input_tokens"] == 1000
                and rows_after_retry[0]["output_tokens"] == 500
                and rows_after_retry[0]["cached_tokens"] == 400
                and rows_after_retry[0]["tokens_known"] is True
                and secret_ok
                and cost_check.get("cost_known") is True
                and abs(float(cost_check["usd"]) - expected_usd) < 1e-12,
                f"rows={len(rows_after_retry)}, usd={cost_check.get('usd')}",
            )

            # 3. Legacy 4-argument call_gemini_with_retry compatibility (mock without usage_metadata)
            class _LegacyModels:
                def generate_content(self, **_kwargs: Any) -> Any:
                    return SimpleNamespace(text="ok")

            legacy_res = brain.call_gemini_with_retry(
                SimpleNamespace(models=_LegacyModels()),
                "gemini-3.1-flash-lite",
                [],
                SimpleNamespace(),
            )
            check(
                "4-arg call_gemini_with_retry backward compatible with responses missing usage_metadata",
                getattr(legacy_res, "text", None) == "ok",
            )

            # 4. Embedding missing token count -> recorded as unknown (None / tokens_known=False), NEVER 0
            class _FakeGenaiModule:
                class Client:
                    def __init__(self, **_kwargs: Any) -> None:
                        self.models = SimpleNamespace(
                            embed_content=lambda **_ek: _FakeEmbedResponse([[0.1, 0.2]], usage_metadata=None)
                        )

            import sys
            import google.genai as _real_genai_mod
            orig_client_cls = _real_genai_mod.Client
            _real_genai_mod.Client = _FakeGenaiModule.Client
            import os
            orig_key = os.environ.get("GEMINI_API_KEY")
            os.environ["GEMINI_API_KEY"] = "test-dummy-key"
            try:
                with ai_usage.usage_context("web_chat", "CH-TEST1"):
                    vecs = rag_hybrid._gemini_embed(["deposit policy"], "RETRIEVAL_QUERY")
            finally:
                _real_genai_mod.Client = orig_client_cls
                if orig_key is None:
                    os.environ.pop("GEMINI_API_KEY", None)
                else:
                    os.environ["GEMINI_API_KEY"] = orig_key

            embed_rows = [r for r in ai_usage.load_usage_records() if r.get("source") == "rag_embed"]
            embed_cost = ai_usage.calculate_record_cost(embed_rows[-1], cfg) if embed_rows else {}
            check(
                "Embedding without token count records unknown (None / tokens_known=False), never 0",
                len(vecs) == 1
                and len(embed_rows) == 1
                and embed_rows[-1]["chat_id"] == "CH-TEST1"
                and embed_rows[-1]["input_tokens"] is None
                and embed_rows[-1]["output_tokens"] is None
                and embed_rows[-1]["cached_tokens"] is None
                and embed_rows[-1]["tokens_known"] is False
                and embed_cost.get("cost_known") is False
                and embed_cost.get("cost_label") == "cost unknown",
            )

            # 5. Unknown model shows tokens + cost_label == "cost unknown" (never 0)
            ai_usage.log_gemini_usage(
                model="gemini-experimental-unknown",
                response=_FakeGenAIResponse(
                    usage_metadata=SimpleNamespace(prompt_token_count=500, candidates_token_count=100)
                ),
                source="cli",
                chat_id="",
            )
            unk_rec = ai_usage.load_usage_records()[-1]
            unk_cost = ai_usage.calculate_record_cost(unk_rec, cfg)
            check(
                "Unknown model keeps tokens and reports 'cost unknown' instead of 0",
                unk_rec["tokens_known"] is True
                and unk_rec["input_tokens"] == 500
                and unk_cost["cost_known"] is False
                and unk_cost["usd"] is None
                and unk_cost["cost_label"] == "cost unknown",
            )

            # 6. Fail-safe logger when log path is unwritable (directory instead of file) -> never crashes caller
            bad_dir = tmp / "not_a_file"
            bad_dir.mkdir()
            ai_usage.AI_USAGE_LOG = bad_dir
            fail_safe_ok = True
            try:
                res_fs = brain.call_gemini_with_retry(
                    SimpleNamespace(models=_LegacyModels()),
                    "gemini-3.1-flash-lite",
                    [],
                    SimpleNamespace(),
                    usage_source="web_chat",
                    usage_chat_id="CH-FAILSAFE",
                )
                fail_safe_ok = getattr(res_fs, "text", None) == "ok"
            except Exception:
                fail_safe_ok = False
            ai_usage.AI_USAGE_LOG = tmp_log
            check("Fail-safe logging error never breaks Gemini call", fail_safe_ok)

            # 7. followup_worker calls brain.call_gemini_with_retry with usage_source='followup_worker'
            class _FuModels:
                def generate_content(self, **_kwargs: Any) -> Any:
                    return _FakeGenAIResponse(
                        text="Salam, Property 109 ke liye viewing book karni hai?",
                        usage_metadata=SimpleNamespace(prompt_token_count=250, candidates_token_count=50),
                    )

            fu_draft = followup_worker.generate_draft_with_gemini(
                {"chat_id": "CH-FU1", "messages": [{"role": "user", "content": "Clifton flat?"}]},
                [{"property_id": "109", "area": "Clifton", "type": "flat", "bedrooms": 3, "listing": "rent", "price_pkr": 220000, "status": "available"}],
                client=SimpleNamespace(models=_FuModels()),
            )
            fu_rows = [r for r in ai_usage.load_usage_records() if r.get("source") == "followup_worker"]
            check(
                "followup_worker logs Gemini draft usage with chat_id",
                bool(fu_draft) and len(fu_rows) == 1 and fu_rows[0]["chat_id"] == "CH-FU1",
            )

            # 8. Single-owner attribution vs Unassigned / Shared + zero double-counting
            tmp_log.unlink(missing_ok=True)
            chats_fixture = [
                {"chat_id": "CH-HAMZA", "areas": ["Clifton"], "properties": ["109"], "messages": []},
                {"chat_id": "CH-SAAD", "areas": ["Gulshan-e-Iqbal"], "properties": ["201"], "messages": []},
                {"chat_id": "CH-SHARED", "areas": ["Clifton", "Gulshan-e-Iqbal"], "properties": [], "messages": []},
                {"chat_id": "CH-NOAREA", "areas": [], "properties": [], "messages": []},
            ]
            t_may = datetime(2027, 1, 2, 12, 0, 0, tzinfo=TZ)
            records_fixture = [
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": "CH-HAMZA", "model": "gemini-3.1-flash-lite", "source": "web_chat", "input_tokens": 1000, "output_tokens": 200, "cached_tokens": 0, "tokens_known": True},
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": "CH-SAAD", "model": "gemini-3.1-flash-lite", "source": "slack", "input_tokens": 500, "output_tokens": 100, "cached_tokens": 0, "tokens_known": True},
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": "CH-SHARED", "model": "gemini-3.1-flash-lite", "source": "web_chat", "input_tokens": 400, "output_tokens": 100, "cached_tokens": 0, "tokens_known": True},
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": "CH-NOAREA", "model": "gemini-3.1-flash-lite", "source": "web_chat", "input_tokens": 300, "output_tokens": 50, "cached_tokens": 0, "tokens_known": True},
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": "", "model": "gemini-embedding-001", "source": "rag_embed", "input_tokens": 200, "output_tokens": 0, "cached_tokens": 0, "tokens_known": True},
            ]
            agents_list = agent.load_agents()
            sa = ai_usage.summarize_super_admin_usage(
                month="2027-01",
                records=records_fixture,
                chats=chats_fixture,
                agents=agents_list,
                prop_area_by_id={"109": "Clifton", "201": "Gulshan-e-Iqbal"},
                pricing=cfg,
            )
            by_owner = {r["owner"]: r for r in sa["rows"]}
            sum_tokens = sum(r["total_tokens"] for r in sa["rows"])
            sum_usd = sum(r["usd"] for r in sa["rows"])
            hamza_summary = ai_usage.summarize_agent_usage(
                "Hamza",
                records=records_fixture,
                chats=chats_fixture,
                agents=agents_list,
                prop_area_by_id={"109": "Clifton", "201": "Gulshan-e-Iqbal"},
                pricing=cfg,
                now=t_may,
            )
            check(
                "Single-agent vs Unassigned/Shared attribution avoids double-counting & totals match rows",
                by_owner["Hamza"]["total_tokens"] == 1200
                and by_owner["Saad"]["total_tokens"] == 600
                and by_owner[ai_usage.UNASSIGNED_LABEL]["total_tokens"] == 1050
                and sa["totals"]["total_tokens"] == sum_tokens == 2850
                and abs(sa["totals"]["usd"] - sum_usd) < 1e-12
                and hamza_summary["chat_count"] == 1
                and hamza_summary["today"]["total_tokens"] == 1200,
                f"total={sa['totals']['total_tokens']}, unassigned={by_owner[ai_usage.UNASSIGNED_LABEL]['total_tokens']}",
            )

            # 9. Verify call-site wiring in app.py, slack_bot.py, rag_hybrid.py, brain.py via AST/source
            app_src = (BASE_DIR / "app.py").read_text(encoding="utf-8")
            slack_src = (BASE_DIR / "slack_bot.py").read_text(encoding="utf-8")
            ast.parse(app_src)
            ast.parse(slack_src)
            check(
                "app.py and slack_bot.py pass usage_source & usage_chat_id cleanly",
                'usage_source="web_chat"' in app_src
                and "usage_chat_id=active_chat_id" in app_src
                and 'usage_source="slack"' in slack_src
                and "usage_chat_id=slack_chat_id" in slack_src,
            )

            # 10. Mocked HTTP USD->PKR auto fetch once/day, 3s timeout, stale cache & config fallbacks
            fx_ign = subprocess.run(["git", "check-ignore", "-q", "ai_exchange_rate.json"], cwd=BASE_DIR)
            captured_reqs: List[tuple[str, Any]] = []
            orig_urlopen = ai_usage.urllib.request.urlopen

            class _FakeHttpResp:
                def __init__(self, payload: bytes):
                    self._payload = payload

                def __enter__(self) -> "_FakeHttpResp":
                    return self

                def __exit__(self, *_a: Any) -> None:
                    return None

                def read(self) -> bytes:
                    return self._payload

            def _mock_urlopen_ok(req: Any, timeout: Any = None) -> _FakeHttpResp:
                url = req.full_url if hasattr(req, "full_url") else str(req)
                captured_reqs.append((url, timeout))
                return _FakeHttpResp(json.dumps({"result": "success", "rates": {"PKR": 279.25}}).encode("utf-8"))

            day1 = datetime(2027, 1, 2, 10, 0, 0, tzinfo=TZ)
            day2 = datetime(2027, 1, 3, 10, 0, 0, tzinfo=TZ)

            # No cache + failing network -> fallback cleanly to ai_pricing.json (276.13)
            def _mock_urlopen_fail(req: Any, timeout: Any = None) -> Any:
                captured_reqs.append(("fail", timeout))
                raise TimeoutError("timed out")

            ai_usage.urllib.request.urlopen = _mock_urlopen_fail
            try:
                fb_info = ai_usage.resolve_usd_to_pkr(now=day1)
            finally:
                ai_usage.urllib.request.urlopen = orig_urlopen

            # Successful fetch on day1 -> cached; second call same day does NOT refetch
            ai_usage.urllib.request.urlopen = _mock_urlopen_ok
            try:
                r1 = ai_usage.resolve_usd_to_pkr(now=day1)
                r2 = ai_usage.resolve_usd_to_pkr(now=day1)
            finally:
                ai_usage.urllib.request.urlopen = orig_urlopen

            # Failing fetch on day2 -> falls back to last saved cached rate (279.25)
            ai_usage.urllib.request.urlopen = _mock_urlopen_fail
            try:
                r3 = ai_usage.resolve_usd_to_pkr(now=day2)
            finally:
                ai_usage.urllib.request.urlopen = orig_urlopen

            ok_calls = [u for u in captured_reqs if u[0] == "https://open.er-api.com/v6/latest/USD"]
            check(
                "USD->PKR auto rate fetches <= once/day with 3s timeout, caches, and falls back safely",
                fx_ign.returncode == 0
                and "ai_exchange_rate.json" in docker_ign
                and abs(float(fb_info["rate"]) - 276.13) < 1e-6
                and fb_info["mode"] == "config_fallback"
                and len(ok_calls) == 1
                and ok_calls[0][1] == 3
                and abs(float(r1["rate"]) - 279.25) < 1e-6
                and r2["mode"] == "auto_cached_today"
                and abs(float(r3["rate"]) - 279.25) < 1e-6
                and r3["mode"] == "auto_stale_cache"
                and "resolve_usd_to_pkr" not in app_src
                and "resolve_usd_to_pkr" not in slack_src,
            )

            # 11. Manual Super Admin override validation + switch back to Auto
            bad_zero = ai_usage.set_manual_exchange_rate("0")
            bad_neg = ai_usage.set_manual_exchange_rate("-5")
            bad_txt = ai_usage.set_manual_exchange_rate("abc")
            good_man = ai_usage.set_manual_exchange_rate("282.5", now=day2)
            man_active = ai_usage.resolve_usd_to_pkr(now=day2)
            cleared = ai_usage.clear_manual_exchange_rate()
            back_auto = ai_usage.resolve_usd_to_pkr(allow_fetch=False, now=day2)
            check(
                "Manual FX override rejects invalid values, overrides auto, and switches back cleanly",
                bad_zero["status"] == "error"
                and bad_neg["status"] == "error"
                and bad_txt["status"] == "error"
                and good_man["status"] == "success"
                and man_active["is_manual"] is True
                and abs(float(man_active["rate"]) - 282.5) < 1e-6
                and cleared["status"] == "success"
                and back_auto["is_manual"] is False
                and abs(float(back_auto["rate"]) - 279.25) < 1e-6,
            )

            # 12. Multi-month Super Admin filter + Top 5 costly chats ordering + badge formatting
            t_dec = datetime(2026, 12, 15, 11, 0, 0, tzinfo=TZ)
            multi_rows = list(records_fixture) + [
                {"timestamp": ai_usage.format_timestamp(t_dec), "chat_id": "CH-HAMZA", "model": "gemini-3.1-flash-lite", "source": "web_chat", "input_tokens": 2000, "output_tokens": 400, "cached_tokens": 0, "tokens_known": True},
            ] + [
                {"timestamp": ai_usage.format_timestamp(t_may), "chat_id": f"CH-H{i}", "model": "gemini-3.1-flash-lite", "source": "web_chat", "input_tokens": 100 * (i + 1), "output_tokens": 50, "cached_tokens": 0, "tokens_known": True}
                for i in range(6)
            ]
            multi_chats = list(chats_fixture) + [
                {"chat_id": f"CH-H{i}", "areas": ["Clifton"], "properties": ["109"], "messages": []}
                for i in range(6)
            ]
            sa_dec = ai_usage.summarize_super_admin_usage(
                month="2026-12", records=multi_rows, chats=multi_chats, agents=agents_list, prop_area_by_id={"109": "Clifton"}, pricing=cfg, usd_to_pkr=280.0
            )
            hamza_top = ai_usage.summarize_agent_usage(
                "Hamza", records=multi_rows, chats=multi_chats, agents=agents_list, prop_area_by_id={"109": "Clifton"}, pricing=cfg, usd_to_pkr=280.0, now=t_may
            )
            b_unknown_tok = ai_usage.format_chat_usage_badge({"calls": 1, "total_tokens": 0, "has_unknown_tokens": True, "has_unknown_cost": True, "known_cost_calls": 0})
            b_none = ai_usage.format_chat_usage_badge(None)
            check(
                "Month filter, Top 5 costliest chats ordering, and unknown token/cost badges behave accurately",
                sa_dec["totals"]["total_tokens"] == 2400
                and len(hamza_top["top_chats"]) == 5
                and hamza_top["top_chats"][0]["usd"] >= hamza_top["top_chats"][-1]["usd"]
                and b_unknown_tok["tokens_text"] == "tokens unknown"
                and b_unknown_tok["cost_text"] == "cost unknown"
                and b_none["cost_text"] == "No tracked usage yet",
            )

            # 13. admin.py UI wiring + ExchangeRate-API attribution + Estimated labels + card HTML rendering
            admin_src = (BASE_DIR / "admin.py").read_text(encoding="utf-8")
            ast.parse(admin_src)
            admin_ns: Dict[str, Any] = {}
            admin_tree = ast.parse(admin_src)
            for node in admin_tree.body:
                if isinstance(node, ast.FunctionDef) and node.name in ("render_chat_card", "_rate_attribution_line"):
                    admin_ns["esc"] = lambda x: str(x)
                    admin_ns["chat_title"] = lambda c: c.get("customer_name") or "Guest"
                    admin_ns["short_time"] = lambda ts: str(ts)[5:16]
                    admin_ns["format_chat_usage_badge"] = ai_usage.format_chat_usage_badge
                    admin_ns["now_karachi"] = ai_usage.now_karachi
                    admin_ns["EXCHANGE_RATE_ATTRIBUTION_URL"] = ai_usage.EXCHANGE_RATE_ATTRIBUTION_URL
                    exec(compile(ast.Module(body=[node], type_ignores=[]), "admin.py", "exec"), admin_ns)
            card_known = admin_ns["render_chat_card"](
                {"chat_id": "CH-1", "customer_name": "Sara", "message_count": 2, "properties": ["109"]},
                "read",
                False,
                usage_info={"calls": 1, "total_tokens": 1200, "usd": 0.0005, "pkr": 0.14, "known_cost_calls": 1, "has_unknown_cost": False, "has_unknown_tokens": False},
            )
            card_unknown = admin_ns["render_chat_card"](
                {"chat_id": "CH-2", "customer_name": "Bilal", "message_count": 2, "properties": []},
                "read",
                False,
                usage_info={"calls": 1, "total_tokens": 0, "usd": 0.0, "pkr": 0.0, "known_cost_calls": 0, "has_unknown_cost": True, "has_unknown_tokens": True},
            )
            rate_line = admin_ns["_rate_attribution_line"]({"rate": 279.25, "date": "2027-01-02", "is_manual": False})
            check(
                "admin.py wires Conversations badges, Agent & Super Admin AI Usage tabs, Estimated & ExchangeRate-API link",
                '"AI Usage"' in admin_src
                and "_render_agent_ai_usage_tab" in admin_src
                and "_render_super_admin_ai_usage_tab" in admin_src
                and "PKR approx. at rate 279.25, 2027-01-02" in rate_line
                and "Rates by ExchangeRate-API" in rate_line
                and "https://www.exchangerate-api.com" in rate_line
                and "Estimated $0.0005" in card_known
                and "tokens unknown" in card_unknown
                and "cost unknown" in card_unknown
                and "<b>Estimated</b>" in admin_src
                and "Switch back to Auto" in admin_src
                and "Top 5 Most Costly Chats" in admin_src
                and admin_src.count("Pending Listings (") >= 2,
            )
    finally:
        ai_usage.AI_USAGE_LOG = orig_log
        ai_usage.AI_PRICING_PATH = orig_pricing
        ai_usage.AI_EXCHANGE_RATE_PATH = orig_rate
        chat_log.CHAT_DIR = orig_chat_dir
        agent.AGENTS_CSV = orig_agents_csv
        agent.PROPERTIES_CSV = orig_props_csv

    after_hashes = _snapshot_real_files()
    check("Real CSVs, logs, and chat_logs unchanged by SHA-256", before_hashes == after_hashes)

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nSUMMARY: {passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
