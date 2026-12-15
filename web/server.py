"""FastAPI application — settings endpoints, SSE analysis stream, static file serving."""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from web import model_list
from web.settings import (
    _SETTINGS_PATH as _DEFAULT_SETTINGS_PATH,
    DEFAULT_WEB_SETTINGS,
    build_run_config,
    load_settings,
    save_settings,
)

SETTINGS_PATH = _DEFAULT_SETTINGS_PATH
_DIST = Path(__file__).parent / "frontend" / "dist"

app = FastAPI(title="TradingAgents Web UI")

_VITE_DEV_ORIGIN = "http://localhost:5173"
_STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _origin_allowed(origin: str, host: str) -> bool:
    """True when ``origin`` is this server itself (or the Vite dev server in dev mode)."""
    if origin == _VITE_DEV_ORIGIN and os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
        return True
    try:
        parsed = urlparse(origin)
        return bool(host) and parsed.scheme in ("http","https") and parsed.netloc == host
    except ValueError:
        return False


class RefuseCrossSiteWrites:
    """Refuse state-changing requests that another website's page sent.

    The server has no login, so any page open in the same browser could
    otherwise approve a policy, change settings or stop a run with a plain
    cross-site POST. Browsers put an ``Origin`` header on such requests;
    clients that send none (curl, scripts) are not browsers and pass.

    Plain ASGI rather than ``@app.middleware`` so the analysis event stream
    passes through untouched.
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in _STATE_CHANGING_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and (not _origin_allowed(origin, headers.get("host", ""))
                                       or not origin.startswith(scope["scheme"] + "://")):
                refusal = JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
                await refusal(scope, receive, send)
                return
        await self.inner(scope, receive, send)


app.add_middleware(RefuseCrossSiteWrites)
from starlette.middleware.trustedhost import TrustedHostMiddleware

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"],
                   www_redirect=False)


# CORS for local Vite dev server — only when TRADINGAGENTS_WEB_DEV=1
if os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[_VITE_DEV_ORIGIN],
        allow_methods=["*"],
        allow_headers=["*"],
    )

_analysis_running: bool = False
_cancel_flag: threading.Event = threading.Event()
_executor = ThreadPoolExecutor(max_workers=1)


# ── Settings endpoints ─────────────────────────────────────────────────────


@app.get("/api/performance")
def performance(days: int = 30, mode: str = ""):
    from tradingagents.evaluator import CASES_DIR
    from tradingagents.outcomes import scoreboard
    if not 1 <= days <= 3650 or mode not in ("","live","legacy","historical"):
        raise HTTPException(status_code=422, detail="Invalid performance filter")
    cases = []
    skipped = 0
    for path in CASES_DIR.glob("*.json"):
        try:
            case = json.loads(path.read_text(encoding="utf8"))
            scoreboard([case],days)
            cases.append(case)
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            skipped += 1
    from tradingagents.run_record import diagnostics
    return dict(scoreboard(cases,days,mode),skipped=skipped,diagnostics=diagnostics(mode))


@app.get("/api/settings")
async def get_settings() -> dict:
    return load_settings(SETTINGS_PATH)


@app.post("/api/settings")
async def post_settings(body: dict) -> dict:
    save_settings(body, SETTINGS_PATH)
    return body


# ── Model lists for the Settings dropdowns ─────────────────────────────────


@app.get("/api/models")
async def get_models() -> dict:
    return model_list.model_lists()


@app.post("/api/models/{provider}/refresh")
async def refresh_models(provider: str) -> dict:
    if provider not in model_list.LISTABLE:
        raise HTTPException(status_code=400, detail=f"{provider} has no model listing")
    try:
        return await asyncio.to_thread(model_list.refresh, provider)
    except model_list.ModelListError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


# ── Stop endpoint ──────────────────────────────────────────────────────────


@app.post("/api/stop")
async def stop_analysis() -> dict:
    global _analysis_running
    _cancel_flag.set()
    _analysis_running = False
    return {"status": "stopped"}


# ── Analyze endpoint (SSE) ─────────────────────────────────────────────────


@app.post("/api/analyze")
async def analyze(body: dict) -> StreamingResponse:
    global _analysis_running
    if _analysis_running:
        raise HTTPException(status_code=409, detail="Analysis already running")

    ticker: str = body.get("ticker", "").strip().upper()
    date: str = body.get("date", "")
    if not ticker or not date:
        raise HTTPException(status_code=422, detail="ticker and date are required")

    from tradingagents.dataflows.utils import safe_ticker_component

    try:
        safe_ticker_component(ticker)
    except ValueError as err:
        raise HTTPException(status_code=422, detail=f"Invalid ticker: {ticker!r}") from err

    from datetime import date as date_type

    try:
        parsed = date_type.fromisoformat(date)
    except ValueError as err:
        raise HTTPException(status_code=422, detail=f"Invalid date format: {date}") from err
    if parsed > date_type.today():
        raise HTTPException(
            status_code=422, detail=f"Analysis date cannot be in the future ({date})"
        )

    web_config = load_settings(SETTINGS_PATH)
    run_config = build_run_config(web_config)
    analysts: list[str] = web_config.get("analysts", DEFAULT_WEB_SETTINGS["analysts"])

    _analysis_running = True
    _cancel_flag.clear()
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    def _run() -> None:
        from cli.stats_handler import StatsCallbackHandler
        from tradingagents.graph.trading_graph import TradingAgentsGraph

        _emitted_sections.clear()
        _analyst_reports.clear()
        report_sections: dict[str, tuple[str, str]] = {}  # section key -> (title, content)
        decision = None
        run_start = time.time()
        saved = False

        def _save_report(final_decision: str | None) -> None:
            """Save the PDF once per run so a page refresh never loses the report."""
            nonlocal saved
            if saved or not report_sections:
                return
            saved = True
            try:
                from web.report_writer import save_report

                path = save_report(
                    ticker, date, list(report_sections.values()), final_decision,
                    time.time() - run_start,
                )
                print(f"Report saved: {path}", flush=True)
                loop.call_soon_threadsafe(queue.put_nowait, {"type": "report_saved", "path": str(path)})
            except Exception as exc:
                print(f"Report not saved: {exc}", flush=True)

        try:
            stats = StatsCallbackHandler()
            graph = TradingAgentsGraph(
                analysts,
                config=run_config,
                debug=False,
                callbacks=[stats],
            )
            init_state = graph.build_initial_state(ticker, date)
            args = graph.propagator.get_graph_args(callbacks=[stats])

            start = time.time()
            trace: list[dict] = []

            for chunk in graph.graph.stream(init_state, **args):
                if _cancel_flag.is_set():
                    break
                events = _translate_chunk(chunk, analysts, stats, start)
                for ev in events:
                    if ev.get("type") == "report_section":
                        report_sections[ev["section"]] = (ev["title"], ev["content"])
                    loop.call_soon_threadsafe(queue.put_nowait, ev)
                trace.append(chunk)

            if trace and not _cancel_flag.is_set():
                from tradingagents.run_record import sections
                final = trace[-1]
                record = final.get("run_record", {})
                final_text = final.get("final_trade_decision","")
                decision = record.get("rating") or graph.process_signal(final_text)
                report_sections.clear()
                report_sections.update({name:(name,body) for name,body in sections(final)})
                loop.call_soon_threadsafe(queue.put_nowait, {
                    "type":"evaluation", "verdict":record.get("verdict","unknown"),
                    "new_rules":record.get("new_rules",0)})
                _save_report(decision)
                loop.call_soon_threadsafe(
                    queue.put_nowait, {"type": "complete", "decision": decision}
                )
        except Exception as exc:
            _save_report(None)  # before the error event, so the page can show where it went
            loop.call_soon_threadsafe(queue.put_nowait, {"type": "error", "message": str(exc)})
        finally:
            _save_report(decision)  # partial report if the run failed or was stopped
            global _analysis_running
            _analysis_running = False
            loop.call_soon_threadsafe(queue.put_nowait, None)

    loop.run_in_executor(_executor, _run)

    async def _generator() -> AsyncGenerator[str, None]:
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Chunk → SSE event translation ─────────────────────────────────────────

_ANALYST_ORDER = ["market", "social", "news", "fundamentals"]
_ANALYST_NAMES = {
    "market": "Market Analyst",
    "social": "Social Analyst",
    "news": "News Analyst",
    "fundamentals": "Fundamentals Analyst",
}
_ANALYST_REPORT_KEYS = {
    "market": "market_report",
    "social": "sentiment_report",
    "news": "news_report",
    "fundamentals": "fundamentals_report",
}
_SECTION_TITLES = {
    "market_report": "Market Analysis",
    "sentiment_report": "Social Sentiment",
    "news_report": "News Analysis",
    "fundamentals_report": "Fundamentals Analysis",
    "bull_report": "Bull Researcher",
    "bear_report": "Bear Researcher",
    "investment_plan": "Research Manager Decision",
    "trader_investment_plan": "Trading Team Plan",
    "aggressive_report": "Aggressive Analyst",
    "conservative_report": "Conservative Analyst",
    "neutral_report": "Neutral Analyst",
    "final_trade_decision": "Portfolio Manager Decision",
    "analyst_review": "Quality Review",
}

# Module-level tracking state — cleared at the start of each _run() call
_emitted_sections: set[str] = set()
_analyst_reports: dict[str, str] = {}


def _translate_chunk(
    chunk: dict,
    selected_analysts: list[str],
    stats_handler: Any,
    start_time: float,
) -> list[dict]:
    """Convert one graph stream chunk into a list of SSE event dicts."""
    events: list[dict] = []

    # ── Analyst statuses ──────────────────────────────────────────────────
    found_active = False
    for key in _ANALYST_ORDER:
        if key not in selected_analysts:
            continue
        report_key = _ANALYST_REPORT_KEYS[key]
        agent_name = _ANALYST_NAMES[key]
        if chunk.get(report_key):
            _analyst_reports[key] = chunk[report_key]
        has_report = bool(_analyst_reports.get(key))
        if has_report:
            if report_key not in _emitted_sections:
                events.append(
                    {
                        "type": "report_section",
                        "section": report_key,
                        "title": _SECTION_TITLES[report_key],
                        "content": _analyst_reports[key],
                    }
                )
                _emitted_sections.add(report_key)
            events.append({"type": "agent_status", "agent": agent_name, "status": "completed"})
        elif not found_active:
            events.append({"type": "agent_status", "agent": agent_name, "status": "in_progress"})
            found_active = True
        else:
            events.append({"type": "agent_status", "agent": agent_name, "status": "pending"})

    # When all selected analysts are done, start research team (only while research hasn't completed)
    if not found_active and selected_analysts and "investment_plan" not in _emitted_sections:
        events.append({"type": "agent_status", "agent": "Bull Researcher", "status": "in_progress"})

    # ── Research team ─────────────────────────────────────────────────────
    if chunk.get("investment_debate_state"):
        debate = chunk["investment_debate_state"]
        bull = (debate.get("bull_history") or "").strip()
        bear = (debate.get("bear_history") or "").strip()
        judge = (debate.get("judge_decision") or "").strip()
        if (bull or bear) and "investment_plan" not in _emitted_sections:
            for agent in ("Bull Researcher", "Bear Researcher", "Research Manager"):
                events.append({"type": "agent_status", "agent": agent, "status": "in_progress"})
        if judge and "investment_plan" not in _emitted_sections:
            # Emit all research team sections together once judge has decided,
            # so each section contains the complete accumulated history.
            if debate.get("history"):
                events.append({"type":"report_section","section":"debate_history",
                               "title":"Research debate", "content":debate["history"]})
            events.append(
                {
                    "type": "report_section",
                    "section": "investment_plan",
                    "title": _SECTION_TITLES["investment_plan"],
                    "content": judge,
                }
            )
            _emitted_sections.add("investment_plan")
            for agent in ("Bull Researcher", "Bear Researcher", "Research Manager"):
                events.append({"type": "agent_status", "agent": agent, "status": "completed"})
            events.append({"type": "agent_status", "agent": "Trader", "status": "in_progress"})

    # ── Trader ────────────────────────────────────────────────────────────
    if chunk.get("trader_investment_plan"):
        if "trader_investment_plan" not in _emitted_sections:
            events.append(
                {
                    "type": "report_section",
                    "section": "trader_investment_plan",
                    "title": _SECTION_TITLES["trader_investment_plan"],
                    "content": chunk["trader_investment_plan"],
                }
            )
            _emitted_sections.add("trader_investment_plan")
            events.append({"type": "agent_status", "agent": "Trader", "status": "completed"})
            events.append(
                {"type": "agent_status", "agent": "Aggressive Analyst", "status": "in_progress"}
            )

    # ── Risk management ───────────────────────────────────────────────────
    if chunk.get("risk_debate_state"):
        risk = chunk["risk_debate_state"]
        agg = (risk.get("aggressive_history") or "").strip()
        con = (risk.get("conservative_history") or "").strip()
        neu = (risk.get("neutral_history") or "").strip()
        judge = (risk.get("judge_decision") or "").strip()
        if agg and "final_trade_decision" not in _emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Aggressive Analyst", "status": "in_progress"}
            )
        if con and "final_trade_decision" not in _emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Conservative Analyst", "status": "in_progress"}
            )
        if neu and "final_trade_decision" not in _emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Neutral Analyst", "status": "in_progress"}
            )
        if judge and "final_trade_decision" not in _emitted_sections:
            # Emit all risk team sections together once PM has decided,
            # so each section contains the complete accumulated history.
            if risk.get("history"):
                events.append({"type":"report_section","section":"risk_history",
                               "title":"Risk debate", "content":risk["history"]})
            events.append(
                {
                    "type": "report_section",
                    "section": "final_trade_decision",
                    "title": _SECTION_TITLES["final_trade_decision"],
                    "content": judge,
                }
            )
            _emitted_sections.add("final_trade_decision")
            for agent in (
                "Aggressive Analyst",
                "Conservative Analyst",
                "Neutral Analyst",
                "Portfolio Manager",
            ):
                events.append({"type": "agent_status", "agent": agent, "status": "completed"})

    # ── Report Critic ─────────────────────────────────────────────────────
    if chunk.get("analyst_review") and "analyst_review" not in _emitted_sections:
        review_full = chunk["analyst_review"]
        # Strip the machine-readable YAML block — evaluator gets the full text separately
        review_display = re.sub(r"```yaml\s*\n.*?```", "", review_full, flags=re.DOTALL).strip()
        events.append({"type": "agent_status", "agent": "Report Critic", "status": "in_progress"})
        events.append(
            {
                "type": "report_section",
                "section": "analyst_review",
                "title": _SECTION_TITLES["analyst_review"],
                "content": review_display,
            }
        )
        _emitted_sections.add("analyst_review")
        events.append({"type": "agent_status", "agent": "Report Critic", "status": "completed"})

    # ── Stats ─────────────────────────────────────────────────────────────
    if chunk.get("run_record",{}).get("summary") and "decision_summary" not in _emitted_sections:
        events.append({"type":"report_section", "section":"decision_summary",
                       "title":"Decision summary", "content":chunk["run_record"]["summary"]})
        _emitted_sections.add("decision_summary")

    s = stats_handler.get_stats()
    events.append(
        {
            "type": "stats",
            "llm_calls": s.get("llm_calls", 0),
            "tool_calls": s.get("tool_calls", 0),
            "tokens_in": s.get("tokens_in", 0),
            "tokens_out": s.get("tokens_out", 0),
            "elapsed_seconds": round(time.time() - start_time, 1),
        }
    )

    return events


# ── Policy memory API ─────────────────────────────────────────────────────


@app.get("/api/policies/candidates")
async def get_policy_candidates() -> list:
    from web.evaluator import list_candidates

    return list_candidates()


@app.get("/api/policies/approved")
async def get_approved_policies() -> list:
    from web.evaluator import list_approved

    return list_approved()


@app.post("/api/policies/{policy_id}/approve")
async def approve_policy(policy_id: str) -> dict:
    from web.evaluator import approve_candidate

    ok = approve_candidate(policy_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Candidate not found: {policy_id}")
    return {"status": "approved", "policy_id": policy_id}


@app.post("/api/policies/{policy_id}/reject")
async def reject_policy(policy_id: str) -> dict:
    from web.evaluator import reject_candidate

    ok = reject_candidate(policy_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Candidate not found: {policy_id}")
    return {"status": "rejected", "policy_id": policy_id}


@app.get("/api/evaluations")
async def get_evaluations() -> list:
    from web.evaluator import list_evaluations

    return list_evaluations()


# ── Static file serving (production) ──────────────────────────────────────

if _DIST.exists():
    app.mount("/assets", StaticFiles(directory=str(_DIST / "assets")), name="assets")

    @app.get("/")
    async def serve_index() -> FileResponse:
        return FileResponse(str(_DIST / "index.html"))

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> FileResponse:
        file = (_DIST / full_path).resolve()
        if file.is_relative_to(_DIST.resolve()) and file.is_file():
            return FileResponse(str(file))
        return FileResponse(str(_DIST / "index.html"))
