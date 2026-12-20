"""A web run from start to finish: stopping it, and what its saved report says.

Uses a stand-in graph so no model or data vendor is called.
"""

import asyncio
import threading
import time

import pytest
from fastapi import HTTPException

import tradingagents.graph.trading_graph as tg
import web.report_writer as rw
import web.server as srv


class _FakeGraph:
    """Emits the market report, waits on ``gate``, then the final decision."""

    gate: threading.Event
    stored: list

    def __init__(self, analysts, config=None, debug=False, callbacks=None):
        self.run_id = config["run_id"]
        self.memory_log = type("M", (), {
            "store_decision": lambda _s, **k: _FakeGraph.stored.append(k["ticker"])})()
        self.propagator = type("P", (), {"get_graph_args": lambda _s, callbacks=None: {}})()
        self.graph = self

    def prepare_run(self, ticker, date, asset_type="stock"):
        return {"fact_sheet": "## Fact sheet for AAA"}

    def prepare_stream(self, state, args):
        return state, args

    def finish_stream(self):
        pass

    def refresh_outcomes(self):
        from web import evaluator

        evaluator.record_due_outcomes()

    def record_run(self, ticker, date, final_state):
        from tradingagents.agents.utils.rating import is_do_not_trade
        from web import evaluator

        decision = final_state["final_trade_decision"]
        evaluator.evaluate_run(self.run_id, ticker, date, "", decision, rating="Buy", run=self.run_stamp())
        final_state["run_record"] = {
            "run_id": self.run_id,
            "rating": "Buy",
            "eligibility": "blocked" if is_do_not_trade(decision) else "review",
            "reasons": ["Missing sections"],
        }
        if final_state.get("final_trade_decision"):
            _FakeGraph.stored.append(ticker)

    def run_stamp(self):
        return {"code_version": "abc1234", "models": {"analysts": "openai:gpt-4.1"},
                "temperature": None, "rules_used": ["C07"], "rules_dropped": [],
                "rules_unreadable": []}

    def stream(self, state, **kwargs):
        yield {"market_report": "market text"}
        _FakeGraph.gate.wait(5)
        yield {"final_trade_decision": _FakeGraph.final_text}

    def process_signal(self, text):
        return "Buy" if text else "Unknown"


@pytest.fixture
def fake_run(tmp_path, monkeypatch):
    _FakeGraph.gate = threading.Event()
    _FakeGraph.stored = []
    _FakeGraph.final_text = "**Rating**: Buy"
    saved = []
    monkeypatch.setattr(tg, "TradingAgentsGraph", _FakeGraph)
    monkeypatch.setattr(srv, "SETTINGS_PATH", tmp_path / "none.json")
    # Never touch the real policy memory: cases, log, candidates all go to tmp,
    # and scoring old cases (a price download) is stubbed.
    import web.evaluator as ev

    for name in ("CANDIDATES_DIR", "POLICIES_DIR", "CASES_DIR"):
        monkeypatch.setattr(ev, name, tmp_path / name.lower())
    monkeypatch.setattr(ev, "POLICY_MEMORY_DIR", tmp_path)
    monkeypatch.setattr(ev, "EVAL_LOG", tmp_path / "evaluation_log.jsonl")
    monkeypatch.setattr(ev, "record_due_outcomes", lambda: 0)
    monkeypatch.setattr(rw, "save_report",
                        lambda ticker, date, sections, decision, duration, **kw:
                        saved.append({"ticker": ticker, "decision": decision,
                                      "titles": [t for t, _ in sections],
                                      "sections": dict(sections), **kw}) or tmp_path / "r.pdf")
    yield saved
    _FakeGraph.gate.set()
    for _ in range(50):                     # let the worker thread finish before the next test
        if not srv._analysis_running:
            break
        time.sleep(0.05)


def _wait_until_idle():
    for _ in range(100):
        if not srv._analysis_running:
            return
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_stopped_run_is_not_revived_by_starting_another(fake_run):
    async def scenario():
        first = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        await first.body_iterator.__anext__()          # the first run is streaming
        with pytest.raises(HTTPException) as stale:
            await srv.stop_analysis("wrong-run")
        assert stale.value.status_code == 409
        assert not srv._cancel_flag.is_set()
        await srv.stop_analysis(first.headers["X-Run-ID"])
        # While the stopped run is still inside a model call, a new run must wait.
        with pytest.raises(HTTPException) as refused:
            await srv.analyze({"ticker": "BBB", "date": "2026-01-02"})
        assert refused.value.status_code == 409
        _FakeGraph.gate.set()
        await asyncio.to_thread(_wait_until_idle)

    asyncio.run(scenario())
    assert _FakeGraph.stored == []                     # no decision written to the memory log
    assert [s["decision"] for s in fake_run] == [None]
    assert fake_run[0].get("stopped") is True


def test_saved_report_lists_sections_the_run_never_produced(fake_run, monkeypatch):
    monkeypatch.setattr(srv, "load_settings",
                        lambda _p: {**srv.DEFAULT_WEB_SETTINGS, "analysts": ["market", "news"]})

    async def scenario():
        resp = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        _FakeGraph.gate.set()
        async for _ in resp.body_iterator:
            pass

    asyncio.run(scenario())
    report = fake_run[0]
    assert report["decision"] == "Buy — Manual review required"
    assert "News Analysis" in report["expected"]
    assert "News Analysis" not in report["titles"]


def test_old_cases_are_scored_only_after_the_report_is_saved(fake_run, monkeypatch):
    import web.evaluator as ev

    order = []
    monkeypatch.setattr(ev, "evaluate_run", lambda *a, **k: {"errors": [], "overall_verdict": "clean"})
    monkeypatch.setattr(ev, "record_due_outcomes", lambda: order.append("outcomes") or 0)
    monkeypatch.setattr(rw, "save_report",
                        lambda *a, **k: order.append("saved") or rw.Path("r.pdf"))

    async def scenario():
        resp = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        _FakeGraph.gate.set()
        async for _ in resp.body_iterator:
            pass
        await asyncio.to_thread(_wait_until_idle)
        for _ in range(50):
            if "outcomes" in order:
                break
            await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert order == ["saved", "outcomes"]


def test_case_is_written_with_the_parsed_rating_even_without_critic_output(fake_run, monkeypatch):
    import web.evaluator as ev

    calls = []
    monkeypatch.setattr(ev, "evaluate_run", lambda *a, **k: calls.append((a, k)) or {"errors": []})
    monkeypatch.setattr(ev, "record_due_outcomes", lambda: 0)

    async def scenario():
        resp = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        _FakeGraph.gate.set()
        async for _ in resp.body_iterator:
            pass

    asyncio.run(scenario())
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert kwargs.get("rating") == "Buy"


def test_do_not_trade_reaches_the_report_status(fake_run, monkeypatch):
    import web.evaluator as ev

    monkeypatch.setattr(ev, "evaluate_run", lambda *a, **k: {"errors": []})
    monkeypatch.setattr(ev, "record_due_outcomes", lambda: 0)
    _FakeGraph.final_text = "**Rating**: Buy\n\n**DO NOT TRADE**: net cash does not reconcile"

    async def scenario():
        resp = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        _FakeGraph.gate.set()
        async for _ in resp.body_iterator:
            pass

    asyncio.run(scenario())
    assert fake_run[0]["decision"] == "Buy — DO NOT TRADE"


def test_report_carries_the_fact_sheet_and_what_produced_it(fake_run, monkeypatch):
    import web.evaluator as ev

    cases = []
    monkeypatch.setattr(ev, "evaluate_run", lambda *a, **k: cases.append(k) or {})

    async def scenario():
        resp = await srv.analyze({"ticker": "AAA", "date": "2026-01-02"})
        _FakeGraph.gate.set()
        async for _ in resp.body_iterator:
            pass

    asyncio.run(scenario())
    sections = fake_run[0]["sections"]
    assert sections["Fact Sheet"] == "## Fact sheet for AAA"
    details = sections["Run details"]
    assert "abc1234" in details and "openai:gpt-4.1" in details and "C07" in details
    assert cases[0]["run"]["code_version"] == "abc1234"     # the case file says the same
    assert _FakeGraph.stored == ["AAA"]                     # finished through record_run
