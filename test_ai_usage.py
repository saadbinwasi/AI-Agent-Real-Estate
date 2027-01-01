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
    orig_chat_dir = chat_log.CHAT_DIR
    orig_agents_csv = agent.AGENTS_CSV
    orig_props_csv = agent.PROPERTIES_CSV

    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tmp_log = tmp / "ai_usage_log.jsonl"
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
    finally:
        ai_usage.AI_USAGE_LOG = orig_log
        ai_usage.AI_PRICING_PATH = orig_pricing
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
