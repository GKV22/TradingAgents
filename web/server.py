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


_LOCAL_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
_NO_FRAMING = [(b"x-frame-options", b"DENY"),
               (b"content-security-policy", b"frame-ancestors 'none'")]


def _host_name(netloc: str) -> str:
    """``localhost:7860`` -> ``localhost``; ``[::1]:7860`` -> ``::1``."""
    try:
        return (urlparse("//" + netloc).hostname or "").lower()
    except ValueError:
        return ""


def _allowed_host_names() -> set[str]:
    """This machine's own names, plus any listed in TRADINGAGENTS_WEB_ALLOWED_HOSTS."""
    extra = os.getenv("TRADINGAGENTS_WEB_ALLOWED_HOSTS", "")
    return set(_LOCAL_HOST_NAMES) | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _origin_allowed(origin: str, host: str) -> bool:
    """True when ``origin`` is this server itself (or the Vite dev server in dev mode)."""
    if origin == _VITE_DEV_ORIGIN and os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
        return True
    return bool(host) and urlparse(origin).netloc == host


class RefuseCrossSiteWrites:
    """Keep other websites away from this login-free local server.

    - Every request must name this machine in its ``Host`` header. A page on
      another site whose name has been re-pointed at 127.0.0.1 (DNS
      rebinding) sends its own name, so it can neither read settings and
      files nor pass the origin check below.
    - State-changing requests that another site's page sent are refused:
      otherwise that page could approve a policy, change settings or stop a
      run. Browsers put an ``Origin`` header on such requests; clients that
      send none (curl, scripts) are not browsers and pass.
    - Responses may not be shown inside another site's frame, so a click on
      Approve cannot be tricked out of the owner.

    Plain ASGI rather than ``@app.middleware`` so the analysis event stream
    passes through untouched.
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if _host_name(host) not in _allowed_host_names():
            refusal = JSONResponse({"detail": "Unknown host name refused"}, status_code=421)
            await refusal(scope, receive, send)
            return
        if scope["method"] in _STATE_CHANGING_METHODS:
            origin = headers.get("origin")
            if origin is not None and not _origin_allowed(origin, host):
                refusal = JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
                await refusal(scope, receive, send)
                return

        async def send_without_framing(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *_NO_FRAMING]}
            await send(message)

        await self.inner(scope, receive, send_without_framing)


app.add_middleware(RefuseCrossSiteWrites)


# CORS for local Vite dev server — only when TRADINGAGENTS_WEB_DEV=1
if os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[_VITE_DEV_ORIGIN],
        allow_methods=["*"],
        allow_headers=["*"],
    )

_analysis_running: bool = False
# The running analysis's own stop signal. A new run gets a new Event, so
# starting a run can never cancel a stop that was asked of an earlier one.
_cancel_flag: threading.Event = threading.Event()
_executor = ThreadPoolExecutor(max_workers=1)


# ── Settings endpoints ─────────────────────────────────────────────────────


@app.get("/api/settings")
async def get_settings() -> dict:
    return load_settings(SETTINGS_PATH)


@app.post("/api/settings")
async def post_settings(body: dict) -> dict:
    # Only the settings the UI knows; anything else is dropped, not stored.
    known = {k: v for k, v in body.items() if k in DEFAULT_WEB_SETTINGS}
    save_settings(known, SETTINGS_PATH)
    return known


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
    # Only signal the run. It stays "running" until its worker has actually
    # finished (a model call in progress cannot be interrupted), so a new run
    # cannot start while the stopped one could still save results.
    _cancel_flag.set()
    return {"status": "stopping" if _analysis_running else "stopped"}


# ── Analyze endpoint (SSE) ─────────────────────────────────────────────────


def _run_details(stamp: dict) -> str:
    """The run stamp as a short markdown list for the saved report."""
    models = "; ".join(f"{role}: {model}" for role, model in stamp.get("models", {}).items())
    temperature = stamp.get("temperature")
    lines = [
        f"- Code version: {stamp.get('code_version', 'unknown')}",
        f"- Models: {models or 'unknown'}",
        "- Temperature: " + ("not set: 0 for OpenAI non-reasoning and Gemini 2 models, "
                             "otherwise the provider's default"
                             if temperature in (None, "") else str(temperature)),
        f"- Approved rules given to the agents ({len(stamp.get('rules_used', []))}): "
        + (", ".join(stamp.get("rules_used", [])) or "none"),
    ]
    if stamp.get("rules_dropped"):
        lines.append("- Rules left out by the cap: " + ", ".join(stamp["rules_dropped"]))
    if stamp.get("rules_unreadable"):
        lines.append("- Rule files that could not be read: " + ", ".join(stamp["rules_unreadable"]))
    return "\n".join(lines)


def _score_due_outcomes(evaluator_module) -> None:
    try:
        evaluator_module.record_due_outcomes()
    except Exception as exc:  # noqa: BLE001 — scoring old cases must never surface as a run error
        print(f"Due outcomes not recorded: {exc}", flush=True)


@app.post("/api/analyze")
async def analyze(body: dict) -> StreamingResponse:
    global _analysis_running, _cancel_flag
    if _analysis_running:
        detail = ("The stopped run is still finishing its current step; try again shortly"
                  if _cancel_flag.is_set() else "Analysis already running")
        raise HTTPException(status_code=409, detail=detail)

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
    cancel = _cancel_flag = threading.Event()
    loop = asyncio.get_running_loop()
    expected_titles = [
        _SECTION_TITLES[_ANALYST_SECTION[a]] for a in analysts if a in _ANALYST_SECTION
    ] + [_SECTION_TITLES[k] for k in _FIXED_SECTIONS]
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
        # Appended after the run's own sections: what the agents were given
        # (the fact sheet) and what produced the report (code, models, rules).
        appendix: dict[str, str] = {}

        def _save_report(final_decision: str | None, problem: str | None = None) -> None:
            """Save the PDF once per run so a page refresh never loses the report."""
            nonlocal saved
            if saved or not report_sections:
                return
            saved = True
            try:
                from web.report_writer import save_report

                path = save_report(
                    ticker, date, list(report_sections.values()) + list(appendix.items()),
                    final_decision,
                    time.time() - run_start, expected=expected_titles, problem=problem,
                    stopped=cancel.is_set(),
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
            # Start the run exactly as the CLI/propagate paths do: score earlier
            # same-ticker decisions, then build the initial state (identity,
            # memory-log context, sector-scoped rules, fact sheet).
            init_state = graph.prepare_run(ticker, date)
            stamp = graph.run_stamp()
            if init_state.get("fact_sheet"):
                appendix["Fact Sheet"] = init_state["fact_sheet"]
            appendix["Run details"] = _run_details(stamp)
            args = graph.propagator.get_graph_args(callbacks=[stats])

            start = time.time()
            trace: list[dict] = []

            for chunk in graph.graph.stream(init_state, **args):
                if cancel.is_set():
                    break
                events = _translate_chunk(chunk, analysts, stats, start)
                for ev in events:
                    if ev.get("type") == "report_section":
                        report_sections[ev["section"]] = (ev["title"], ev["content"])
                    loop.call_soon_threadsafe(queue.put_nowait, ev)
                trace.append(chunk)

            if trace and not cancel.is_set():
                # Each chunk is a per-node delta — scan all to find key fields.
                final_trade_decision = ""
                analyst_review_text = ""
                for chunk in trace:
                    if chunk.get("final_trade_decision"):
                        final_trade_decision = chunk["final_trade_decision"]
                    if chunk.get("analyst_review"):
                        analyst_review_text = chunk["analyst_review"]

                rating = graph.process_signal(final_trade_decision)
                from tradingagents.agents.utils.rating import is_do_not_trade

                # The report header and the page show the flag beside the rating.
                decision = (f"{rating} — DO NOT TRADE" if is_do_not_trade(final_trade_decision)
                            else rating)
                # Finish exactly as the CLI/propagate paths do: state log and
                # the decision stored for a later lesson. Chunks are full states.
                try:
                    graph.record_run(ticker, date, {**init_state, **trace[-1]})
                except Exception as exc:  # never let logging break the report
                    print(f"Run not recorded: {exc}", flush=True)

                # Case file (with the pipeline's rating) and, when the critic
                # produced a review, the evaluation log and candidate rules.
                if final_trade_decision:
                    run_id = f"{ticker}-{date}-{int(time.time())}"
                    try:
                        from web import evaluator

                        record = evaluator.evaluate_run(
                            run_id, ticker, date, analyst_review_text, final_trade_decision,
                            rating=rating, run=stamp,
                        )
                        if analyst_review_text:
                            loop.call_soon_threadsafe(queue.put_nowait, {
                                "type": "evaluation",
                                "verdict": record.get("overall_verdict"),
                                "new_rules": record.get("candidates_written", 0),
                            })
                    except Exception as exc:  # never let evaluation failure break the stream
                        print(f"Run evaluation not recorded: {exc}", flush=True)

                _save_report(decision)
                loop.call_soon_threadsafe(
                    queue.put_nowait, {"type": "complete", "decision": decision}
                )
                # Scoring earlier cases fetches prices: only once this run's
                # report is safely saved, and off the run's own thread.
                from web import evaluator as _ev

                threading.Thread(target=_score_due_outcomes, args=(_ev,), daemon=True).start()
        except Exception as exc:
            # before the error event, so the page can show where it went
            _save_report(decision, problem=f"{type(exc).__name__}: {exc}")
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
_ANALYST_SECTION = {
    "market": "market_report",
    "social": "sentiment_report",
    "news": "news_report",
    "fundamentals": "fundamentals_report",
}
# Sections every run produces after the analysts.
_FIXED_SECTIONS = (
    "bull_report", "bear_report", "investment_plan", "trader_investment_plan",
    "aggressive_report", "conservative_report", "neutral_report",
    "final_trade_decision", "analyst_review",
)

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
            if bull:
                events.append(
                    {
                        "type": "report_section",
                        "section": "bull_report",
                        "title": _SECTION_TITLES["bull_report"],
                        "content": bull,
                    }
                )
                _emitted_sections.add("bull_report")
            if bear:
                events.append(
                    {
                        "type": "report_section",
                        "section": "bear_report",
                        "title": _SECTION_TITLES["bear_report"],
                        "content": bear,
                    }
                )
                _emitted_sections.add("bear_report")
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
            if agg:
                events.append(
                    {
                        "type": "report_section",
                        "section": "aggressive_report",
                        "title": _SECTION_TITLES["aggressive_report"],
                        "content": agg,
                    }
                )
                _emitted_sections.add("aggressive_report")
            if con:
                events.append(
                    {
                        "type": "report_section",
                        "section": "conservative_report",
                        "title": _SECTION_TITLES["conservative_report"],
                        "content": con,
                    }
                )
                _emitted_sections.add("conservative_report")
            if neu:
                events.append(
                    {
                        "type": "report_section",
                        "section": "neutral_report",
                        "title": _SECTION_TITLES["neutral_report"],
                        "content": neu,
                    }
                )
                _emitted_sections.add("neutral_report")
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
        # Only files inside the built front end; any other path (absolute,
        # "..", encoded separators) gets the page itself.
        dist = _DIST.resolve()
        try:
            file = (dist / full_path).resolve()
        except (OSError, ValueError):
            file = dist
        if file.is_relative_to(dist) and file.is_file():
            return FileResponse(str(file))
        return FileResponse(str(dist / "index.html"))
