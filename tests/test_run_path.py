"""Every entry point (CLI, propagate, web) starts and finishes a run the same
way, and a run records what produced it: code version, models, temperature,
the rules it was given and the fact sheet."""

import json
from unittest.mock import MagicMock

from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.policy_store import PolicySelection


def test_prepare_run_defers_scoring_until_after_report():
    g, order = MagicMock(), []
    g.config = {}
    g._resolve_pending_entries.side_effect = lambda t: order.append("score")
    g.build_initial_state.side_effect = lambda t, d, a: order.append("state") or {"s": 1}
    assert TradingAgentsGraph.prepare_run(g, "ZS", "2026-12-14") == {"s": 1}
    assert order == ["state"]
    assert g.ticker == "ZS"


def test_prepare_run_goes_on_when_scoring_old_decisions_fails():
    g = MagicMock()
    g.config = {}
    g._resolve_pending_entries.side_effect = RuntimeError("price feed down")
    g.build_initial_state.return_value = {"s": 1}
    assert TradingAgentsGraph.prepare_run(g, "ZS", "2026-12-14") == {"s": 1}


def test_record_run_keeps_unverified_decision_but_excludes_it_from_memory():
    g = MagicMock()
    g.config = {}
    state = {"company_of_interest": "ZS", "trade_date": "2026-12-14", "final_trade_decision": "**Rating**: Hold"}
    TradingAgentsGraph.record_run(g, "ZS", "2026-12-14", state)
    assert g.curr_state is state
    g._log_state.assert_called_with("2026-12-14", state)
    assert state["run_record"]["rating"] == "Hold"
    assert state["run_record"]["eligibility"] != "eligible"
    g.memory_log.store_decision.assert_not_called()


def test_record_run_without_a_decision_stores_none():
    g = MagicMock()
    TradingAgentsGraph.record_run(g, "ZS", "2026-12-14", {"final_trade_decision": ""})
    g.memory_log.store_decision.assert_not_called()


def _stamped_graph():
    g = MagicMock()
    g.config = {"temperature": None, "llm_provider": "openai"}
    g.role_llm_configs = {"analysts": {"provider": "openai", "model": "gpt-4.1-mini"},
                          "portfolio_manager": {"provider": "anthropic", "model": "claude-opus-5-5"}}
    g.last_policy_selection = PolicySelection(text="R", used=["C07"], dropped=["X1"],
                                              unreadable=["BAD.yaml"])
    return g


def test_run_stamp_names_code_models_temperature_and_rules():
    stamp = TradingAgentsGraph.run_stamp(_stamped_graph())
    assert stamp["code_version"]
    assert stamp["models"] == {"analysts": "openai:gpt-4.1-mini",
                               "portfolio_manager": "anthropic:claude-opus-5-5"}
    assert "temperature" in stamp
    assert stamp["rules_used"] == ["C07"] and stamp["rules_dropped"] == ["X1"]
    assert stamp["rules_unreadable"] == ["BAD.yaml"]


def test_state_log_keeps_the_fact_sheet_and_run_stamp(tmp_path):
    g = _stamped_graph()
    g.config["results_dir"] = str(tmp_path)
    g.ticker = "ZS"
    g.log_states_dict = {}
    g.run_stamp.return_value = {"code_version": "abc1234"}
    debate = dict.fromkeys(("bull_history", "bear_history", "history", "current_response", "judge_decision"), "")
    risk = dict.fromkeys(("aggressive_history", "conservative_history", "neutral_history", "history", "judge_decision"), "")
    state = {"company_of_interest": "ZS", "trade_date": "2026-12-14", "market_report": "",
             "sentiment_report": "", "news_report": "", "fundamentals_report": "",
             "investment_debate_state": debate, "trader_investment_plan": "",
             "risk_debate_state": risk, "investment_plan": "", "final_trade_decision": "x",
             "fact_sheet": "## Fact sheet"}
    TradingAgentsGraph._log_state(g, "2026-12-14", state)
    saved = json.loads(next(tmp_path.rglob("full_states_log_2026-12-14.json")).read_text("utf-8"))
    assert saved["fact_sheet"] == "## Fact sheet"
    assert saved["run"] == {"code_version": "abc1234"}


def test_every_entry_point_uses_the_shared_start_and_finish():
    # The CLI and web UI stream the graph themselves for their live displays;
    # they must still start and finish runs through the graph's own steps.
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in ("cli/main.py", "web/server.py"):
        src = (root / path).read_text(encoding="utf-8")
        assert "prepare_run(" in src and "record_run(" in src, path
        assert "build_initial_state(" not in src and "store_decision(" not in src, path
