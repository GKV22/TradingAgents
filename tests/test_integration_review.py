import json
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from tests.test_phase3_valuation import sample
from tradingagents import evaluator
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.integrity import review
from tradingagents.reporting import committee_summary
from web.server import app


def complete():
    state, cfg = sample()
    state["decision_data"].update(do_not_trade=False, entry_status="ready", entry_price=100,
                                  stop_loss=90, invalidation="Loss of support")
    state.update(run_id="control", selected_analysts=["market"], market_report="History",
                 investment_plan="Rating: Buy", trader_investment_plan="Ready",
                 investment_debate_state={"history": "Research"}, risk_debate_state={"history": "Risk"},
                 final_trade_decision="**Rating**: Buy",
                 analyst_review="```yaml\nrun_summary: {overall_verdict: clean}\nerrors: []\n```",
                 run_stamp={"models": {}})
    return state, cfg


def test_report_identity_and_duplicate_protection(tmp_path, monkeypatch):
    state, cfg = complete()
    monkeypatch.delenv("TRADINGAGENTS_POSTGRES_DSN", raising=False)
    for field in ("CASES_DIR", "POLICIES_DIR", "CANDIDATES_DIR", "EVAL_LOG", "POLICY_MEMORY_DIR"):
        monkeypatch.setattr(evaluator, field, tmp_path / field)
    g = object.__new__(TradingAgentsGraph)
    g.ticker = "ABC"
    g.config = {**cfg, "results_dir": str(tmp_path)}
    g.log_states_dict = {}
    g.memory_log = MagicMock()
    g.record_run("ABC", state["trade_date"], state)
    assert state["run_record"]["eligibility"] == "eligible", state["run_record"]
    assert "123" in committee_summary(state)
    assert g.memory_log.store_decision.call_count == 1
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/api/performance?mode=historical").json()["eligible"] == 1
    assert client.get("/api/performance?days=9").status_code == 422
    saved = next(tmp_path.rglob("run_control.json"))
    original = json.loads(saved.read_text())
    state["final_trade_decision"] = "**Rating**: Sell"
    g.record_run("ABC", state["trade_date"], state)
    assert state["run_record"]["error"]
    assert json.loads(saved.read_text()) == original
    g.record_run("DEF", state["trade_date"], state)
    assert state["run_record"]["error"] == "Run identity mismatch"


def test_restrictions_and_incomplete_outputs():
    state, _ = complete()
    valuation = {"blocked": False}
    for key, value in (("analyst_review", "invalid"), ("market_report", "**[INCOMPLETE REPORT: cutoff]"),
                       ("analyst_review", state["analyst_review"] * 2)):
        assert review({**state, key: value}, valuation)["eligibility"] == "review"
    state["decision_data"].pop("do_not_trade")
    assert review(state, valuation)["eligibility"] == "review"
    state["decision_data"].update(do_not_trade=False, do_not_trade_reason="Not reconciled")
    assert review(state, valuation)["eligibility"] == "review"
    state["analyst_review"] = state["analyst_review"].replace("clean", "do_not_trade")
    assert review(state, valuation)["eligibility"] == "blocked"


def test_historical_run_omits_current_rules_and_metadata():
    graph = MagicMock()
    graph.config = {}
    graph.propagator.create_initial_state.return_value = {}
    with patch("tradingagents.graph.trading_graph.resolve_instrument_identity") as identity, \
            patch("tradingagents.graph.trading_graph.select_approved_policies") as policies, \
            patch("tradingagents.graph.trading_graph.build_fact_sheet", return_value=""):
        TradingAgentsGraph.build_initial_state(graph, "ABC", "2024-02-01")
    identity.assert_not_called()
    policies.assert_not_called()
