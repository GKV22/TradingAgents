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
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from tradingagents.privacy import redact
from web import model_list
from web.paths import analysis_date, valid_component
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
        if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[::1\])(?::[0-9]{1,5})?", netloc):
            return ""
        parsed = urlparse("//" + netloc)
        if parsed.port == 0:
            return ""
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _allowed_host_names() -> set[str]:
    """This machine's own names, plus any listed in TRADINGAGENTS_WEB_ALLOWED_HOSTS."""
    extra = os.getenv("TRADINGAGENTS_WEB_ALLOWED_HOSTS", "")
    return set(_LOCAL_HOST_NAMES) | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _origin_allowed(origin: str, host: str, scheme: str = "http") -> bool:
    """True when ``origin`` is this server itself (or the Vite dev server in dev mode)."""
    if origin == _VITE_DEV_ORIGIN and os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
        return True
    return bool(host) and origin == f"{scheme}://{host}"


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
        # Reject unsafe decoded components before either static file handler
        # can resolve a drive, UNC path or device name on Windows.
        path = scope["path"]
        if path != "/" and not all(valid_component(part) for part in path[1:].removesuffix("/").split("/")):
            await JSONResponse({"detail": "Invalid path"}, status_code=404)(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        peer = scope.get("client")
        if (len(headers.getlist("host")) != 1 or _host_name(host) not in _allowed_host_names()
                or (peer and peer[0] not in _LOCAL_HOST_NAMES and peer[0] != "testclient")):
            refusal = JSONResponse({"detail": "Unknown host name refused"}, status_code=421)
            await refusal(scope, receive, send)
            return
        if scope["method"] in _STATE_CHANGING_METHODS:
            origin = headers.get("origin")
            if (len(headers.getlist("origin")) > 1 or
                    (origin is not None and not _origin_allowed(origin, host, scope["scheme"]))):
                refusal = JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
                await refusal(scope, receive, send)
                return

        async def send_without_framing(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *_NO_FRAMING]}
            await send(message)

        await self.inner(scope, receive, send_without_framing)





# CORS for local Vite dev server — only when TRADINGAGENTS_WEB_DEV=1
if os.getenv("TRADINGAGENTS_WEB_DEV") == "1":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[_VITE_DEV_ORIGIN],
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.add_middleware(RefuseCrossSiteWrites)

_analysis_running: bool = False
_active_run_id: str | None = None
_run_lock = threading.Lock()
_finalizing = False
# The running analysis's own stop signal. A new run gets a new Event, so
# starting a run can never cancel a stop that was asked of an earlier one.
_cancel_flag: threading.Event = threading.Event()
_executor = ThreadPoolExecutor(max_workers=1)


# ── Settings endpoints ─────────────────────────────────────────────────────


@app.get("/api/settings")
async def get_settings() -> dict:
    try:
        return load_settings(SETTINGS_PATH)
    except (ValueError, TypeError, OSError) as exc:
        raise HTTPException(status_code=422, detail="Invalid saved settings. Check web_config.json.") from exc


@app.post("/api/settings")
async def post_settings(body: dict) -> dict:
    # Only the settings the UI knows; anything else is dropped, not stored.
    known = {k: v for k, v in body.items() if k in DEFAULT_WEB_SETTINGS}
    try:
        save_settings(known, SETTINGS_PATH)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=redact(str(exc))) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Unable to save settings.") from exc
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
        local = build_run_config(await get_settings())["local_only"]
        if local and provider != "ollama":
            raise HTTPException(status_code=403, detail="Remote model listing is disabled.")
        return await asyncio.to_thread(model_list.refresh, provider, local_only=local)
    except model_list.ModelListError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


# ── Stop endpoint ──────────────────────────────────────────────────────────


@app.post("/api/stop")
async def stop_analysis(run_id: str | None = None) -> dict:
    # The worker remains reserved until its current model call returns.
    with _run_lock:
        if not _analysis_running:
            return {"status": "stopped"}
        if not run_id or run_id != _active_run_id or _finalizing:
            raise HTTPException(status_code=409, detail="This run cannot be stopped.")
        _cancel_flag.set()
        return {"status": "stopping", "run_id": run_id}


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


def _score_due_outcomes(graph) -> None:
    try:
        graph.refresh_outcomes()
    except Exception as exc:
        print(f"Due outcomes not recorded: {type(exc).__name__}", flush=True)


@app.post("/api/analyze")
async def analyze(body: dict) -> StreamingResponse:
    global _analysis_running, _cancel_flag, _active_run_id, _finalizing
    if not isinstance(body.get("ticker"), str) or not isinstance(body.get("date"), str):
        raise HTTPException(status_code=422, detail="ticker and date must be strings")
    ticker: str = body["ticker"].strip().upper()
    date: str = body.get("date", "")
    if not ticker or not date:
        raise HTTPException(status_code=422, detail="ticker and date are required")

    from datetime import date as date_type

    try:
        parsed = analysis_date(ticker, date)
    except ValueError as err:
        raise HTTPException(status_code=422, detail="Invalid ticker or date (YYYY-MM-DD)") from err
    if parsed > date_type.today():
        raise HTTPException(
            status_code=422, detail=f"Analysis date cannot be in the future ({date})"
        )

    web_config = await get_settings()
    run_config = build_run_config(web_config)
    analysts: list[str] = web_config.get("analysts", DEFAULT_WEB_SETTINGS["analysts"])

    run_id = run_config["run_id"] = uuid4().hex
    cancel = threading.Event()
    loop = asyncio.get_running_loop()
    expected_titles = [
        _SECTION_TITLES[_ANALYST_SECTION[a]] for a in analysts if a in _ANALYST_SECTION
    ] + [_SECTION_TITLES[k] for k in _FIXED_SECTIONS]
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    def emit(event: dict | None) -> None:
        if not loop.is_closed():
            loop.call_soon_threadsafe(queue.put_nowait, None if event is None else {**event, "run_id": run_id})

    def _run() -> None:
        global _analysis_running, _active_run_id, _finalizing
        emitted_sections: set[str] = set()
        analyst_reports: dict[str, str] = {}
        report_sections: dict[str, tuple[str, str]] = {}
        run_start = time.monotonic()
        appendix = {"Run ID": run_id}
        state: dict = {"run_id": run_id}
        record: dict = {}
        graph = None
        problem = None
        report_status = "unavailable"
        try:
            from cli.stats_handler import StatsCallbackHandler
            from tradingagents.graph.trading_graph import TradingAgentsGraph

            stats = StatsCallbackHandler()
            graph = TradingAgentsGraph(analysts, config=run_config, debug=False, callbacks=[stats])
            init = graph.prepare_run(ticker, date)
            state.update(init)
            appendix["Run ID"] = state["run_id"]
            if init.get("fact_sheet"):
                appendix["Fact Sheet"] = redact(init["fact_sheet"])
            appendix["Run details"] = redact(_run_details(init.get("run_stamp") or graph.run_stamp()))
            args = graph.propagator.get_graph_args(callbacks=[stats])
            init, args = graph.prepare_stream(init, args)
            start = time.time()
            if not cancel.is_set():
                from itertools import chain

                for chunk in chain((state,) if init is None else (), graph.graph.stream(init, **args)):
                    if cancel.is_set():
                        break
                    state.update(chunk)
                    for event in _translate_chunk(chunk, analysts, stats, start, emitted_sections, analyst_reports):
                        if event["type"] == "report_section":
                            event["content"] = redact(event["content"])
                            report_sections[event["section"]] = (event["title"], event["content"])
                        emit(event)
            if not cancel.is_set() and not state.get("final_trade_decision"):
                problem = "No portfolio decision was produced."
        except Exception as exc:
            problem = f"Analysis interrupted ({type(exc).__name__})."
        try:
            with _run_lock:
                _finalizing = True
            if graph is not None and not cancel.is_set() and state.get("final_trade_decision"):
                if problem:
                    state["run_error"] = problem
                try:
                    graph.record_run(ticker, date, state)
                    record = state["run_record"]
                    if record.get("run_id") != state["run_id"]:
                        raise ValueError("Mismatched run record")
                    if record.get("error"):
                        problem = "Run persistence or evaluation failed."
                except Exception as exc:
                    record = {}
                    problem = f"Run record unavailable ({type(exc).__name__})."

            rating = record.get("rating", "Unknown")
            eligibility = record.get("eligibility", "review")
            if eligibility not in ("eligible", "blocked") or (problem and eligibility != "blocked"):
                eligibility = "review"
            reasons = [redact(str(reason)) for reason in record.get("reasons", [])]
            if problem:
                reasons.append(problem)
            if record:
                from tradingagents.reporting import committee_summary

                summary = committee_summary(state)
                heading = "Investment committee summary"
                report_sections = {"summary": (heading, summary), **report_sections}
                emit({"type": "report_section", "section": "summary", "title": heading, "content": summary})
                appendix["Decision controls"] = "\n".join([f"- {r}" for r in reasons]) or "No outstanding flags"
                emit({"type": "evaluation", "verdict": record.get("verdict") or "unknown",
                      "new_rules": record.get("new_rules", 0)})
            label = {"blocked": "DO NOT TRADE", "review": "Manual review required",
                     "eligible": "Eligible for review"}[eligibility]
            decision = f"{rating} — {label}" if record else None
            if report_sections:
                try:
                    from web.report_writer import save_report

                    path = save_report(
                        ticker, date, list(report_sections.values()) + list(appendix.items()),
                        decision, time.monotonic() - run_start, expected=expected_titles,
                        problem=problem, stopped=cancel.is_set(),
                    )
                    report_status = path.suffix.lstrip(".")
                    emit({"type": "report_saved", "path": path.name})
                except Exception as exc:
                    report_status = "failed"
                    problem = f"Report save failed ({type(exc).__name__})."
                    reasons.append(problem)
            event_type = "stopped" if cancel.is_set() else "error" if problem else "complete"
            emit({"type": event_type, "message": problem, "decision": decision,
                  "rating": rating, "eligibility": eligibility, "reasons": reasons,
                  "entry_status": record.get("entry_status", "insufficient"),
                  "record_id": state["run_id"], "report_status": report_status, "recorded": bool(record) and not record.get("error")})
            if record and report_status in ("pdf", "html"):
                threading.Thread(target=_score_due_outcomes, args=(graph,), daemon=True).start()
        except Exception as exc:
            emit({"type": "error", "message": f"Finalization failed ({type(exc).__name__})."})
        finally:
            if graph is not None:
                try:
                    graph.finish_stream()
                except Exception as exc:
                    print(f"Checkpoint cleanup failed ({type(exc).__name__})", flush=True)
            with _run_lock:
                _analysis_running = False
                _active_run_id = None
                _finalizing = False
            emit(None)

    with _run_lock:
        if _analysis_running:
            detail = ("The stopped run is still finishing its current step; try again shortly"
                      if _cancel_flag.is_set() else "Analysis already running")
            raise HTTPException(status_code=409, detail=detail)
        _analysis_running = True
        _active_run_id = run_id
        _cancel_flag = cancel
        try:
            loop.run_in_executor(_executor, _run)
        except Exception as exc:
            _analysis_running = False
            _active_run_id = None
            raise HTTPException(status_code=503, detail="Worker unavailable") from exc

    async def _generator() -> AsyncGenerator[str, None]:
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={"X-Run-ID": run_id, "Cache-Control": "no-store", "X-Accel-Buffering": "no"},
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

def _translate_chunk(
    chunk: dict,
    selected_analysts: list[str],
    stats_handler: Any,
    start_time: float,
    emitted_sections: set[str],
    analyst_reports: dict[str, str],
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
            analyst_reports[key] = chunk[report_key]
        has_report = bool(analyst_reports.get(key))
        if has_report:
            if report_key not in emitted_sections:
                events.append(
                    {
                        "type": "report_section",
                        "section": report_key,
                        "title": _SECTION_TITLES[report_key],
                        "content": analyst_reports[key],
                    }
                )
                emitted_sections.add(report_key)
            events.append({"type": "agent_status", "agent": agent_name, "status": "completed"})
        elif not found_active:
            events.append({"type": "agent_status", "agent": agent_name, "status": "in_progress"})
            found_active = True
        else:
            events.append({"type": "agent_status", "agent": agent_name, "status": "pending"})

    # When all selected analysts are done, start research team (only while research hasn't completed)
    if not found_active and selected_analysts and "investment_plan" not in emitted_sections:
        events.append({"type": "agent_status", "agent": "Bull Researcher", "status": "in_progress"})

    # ── Research team ─────────────────────────────────────────────────────
    if chunk.get("investment_debate_state"):
        debate = chunk["investment_debate_state"]
        bull = (debate.get("bull_history") or "").strip()
        bear = (debate.get("bear_history") or "").strip()
        judge = (debate.get("judge_decision") or "").strip()
        if (bull or bear) and "investment_plan" not in emitted_sections:
            for agent in ("Bull Researcher", "Bear Researcher", "Research Manager"):
                events.append({"type": "agent_status", "agent": agent, "status": "in_progress"})
        if judge and "investment_plan" not in emitted_sections:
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
                emitted_sections.add("bull_report")
            if bear:
                events.append(
                    {
                        "type": "report_section",
                        "section": "bear_report",
                        "title": _SECTION_TITLES["bear_report"],
                        "content": bear,
                    }
                )
                emitted_sections.add("bear_report")
            events.append(
                {
                    "type": "report_section",
                    "section": "investment_plan",
                    "title": _SECTION_TITLES["investment_plan"],
                    "content": judge,
                }
            )
            emitted_sections.add("investment_plan")
            for agent in ("Bull Researcher", "Bear Researcher", "Research Manager"):
                events.append({"type": "agent_status", "agent": agent, "status": "completed"})
            events.append({"type": "agent_status", "agent": "Trader", "status": "in_progress"})

    # ── Trader ────────────────────────────────────────────────────────────
    if (
        chunk.get("trader_investment_plan")
        and "trader_investment_plan" not in emitted_sections
    ):
        events.append(
            {
                "type": "report_section",
                "section": "trader_investment_plan",
                "title": _SECTION_TITLES["trader_investment_plan"],
                "content": chunk["trader_investment_plan"],
            }
        )
        emitted_sections.add("trader_investment_plan")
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
        if agg and "final_trade_decision" not in emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Aggressive Analyst", "status": "in_progress"}
            )
        if con and "final_trade_decision" not in emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Conservative Analyst", "status": "in_progress"}
            )
        if neu and "final_trade_decision" not in emitted_sections:
            events.append(
                {"type": "agent_status", "agent": "Neutral Analyst", "status": "in_progress"}
            )
        if judge and "final_trade_decision" not in emitted_sections:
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
                emitted_sections.add("aggressive_report")
            if con:
                events.append(
                    {
                        "type": "report_section",
                        "section": "conservative_report",
                        "title": _SECTION_TITLES["conservative_report"],
                        "content": con,
                    }
                )
                emitted_sections.add("conservative_report")
            if neu:
                events.append(
                    {
                        "type": "report_section",
                        "section": "neutral_report",
                        "title": _SECTION_TITLES["neutral_report"],
                        "content": neu,
                    }
                )
                emitted_sections.add("neutral_report")
            events.append(
                {
                    "type": "report_section",
                    "section": "final_trade_decision",
                    "title": _SECTION_TITLES["final_trade_decision"],
                    "content": judge,
                }
            )
            emitted_sections.add("final_trade_decision")
            for agent in (
                "Aggressive Analyst",
                "Conservative Analyst",
                "Neutral Analyst",
                "Portfolio Manager",
            ):
                events.append({"type": "agent_status", "agent": agent, "status": "completed"})

    # ── Report Critic ─────────────────────────────────────────────────────
    if chunk.get("analyst_review") and "analyst_review" not in emitted_sections:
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
        emitted_sections.add("analyst_review")
        events.append({"type": "agent_status", "agent": "Report Critic", "status": "completed"})

    # ── Stats ─────────────────────────────────────────────────────────────
    s = stats_handler.get_stats()
    events.append(
        {
            "type": "stats",
            "total_cost": s.get("total_cost"),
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
        if not re.fullmatch(r"[A-Z0-9-]{1,64}", policy_id):
            raise HTTPException(status_code=404, detail="Invalid policy ID")
        raise HTTPException(status_code=409, detail="Policy is no longer pending.")
    return {"status": "approved", "policy_id": policy_id}


@app.post("/api/policies/{policy_id}/reject")
async def reject_policy(policy_id: str) -> dict:
    from web.evaluator import reject_candidate

    ok = reject_candidate(policy_id)
    if not ok:
        if not re.fullmatch(r"[A-Z0-9-]{1,64}", policy_id):
            raise HTTPException(status_code=404, detail="Invalid policy ID")
        raise HTTPException(status_code=409, detail="Policy is no longer pending.")
    return {"status": "rejected", "policy_id": policy_id}


@app.get("/api/performance")
def performance(days: int = 30, mode: str = "prospective"):
    from tradingagents.evaluator import performance as summarize
    from tradingagents.outcomes import HORIZONS

    if days not in HORIZONS or mode not in ("prospective", "historical"):
        raise HTTPException(status_code=422, detail="Unsupported sample or horizon")
    return summarize(days, mode)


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
        except (OSError, ValueError, RuntimeError):
            file = dist
        if file.is_relative_to(dist) and file.is_file():
            return FileResponse(str(file))
        return FileResponse(str(dist / "index.html"))
