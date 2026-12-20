import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_ratings
from tests.test_integration_review import complete
from tradingagents.integrity import review
from tradingagents.validation import assess


def saved():
    state, config = complete()
    state["decision_data"].update(price_target=123.0, manager_rating="Buy", rating_basis="method")
    state["run_record"] = review(state, assess(state, config))
    return state


def test_it_shares_no_code_with_what_it_checks():
    source = inspect.getsource(check_ratings)
    assert "tradingagents" not in source


def test_a_correct_run_passes():
    out = check_ratings.check(saved())
    assert (out["problems"], out["rating"], out["target"]) == ([], "Buy", 123.0)


def test_wrong_rating_target_and_upside_are_caught():
    run = saved()
    run["decision_data"].update(rating="Hold", price_target=140.0)
    run["run_record"]["valuation"]["expected_pct"] = 40.0
    assert len(check_ratings.check(run)["problems"]) == 3


def test_missing_peer_reason_is_caught():
    run = saved()
    run["facts"]["peers"] = {"forward_pe": {"n": 8, "median": 14, "low": 12, "high": 16}}
    assert any("peer" in p for p in check_ratings.check(run)["problems"])


def test_evidence_moves_the_rating_one_step_and_buy_needs_the_two_to_one_test():
    run = saved()
    run["facts"]["evidence"] = {"estimates": {"change_pct": -5, "up": 0, "down": 3},
                                "sector": {"points_63": -9, "points_126": -8}}
    out = check_ratings.check(run)
    assert out["rating"] == "Overweight"
    run = saved()
    run["decision_data"]["valuation"]["bear"]["metric"] = 1.0
    run["decision_data"]["valuation"]["base"]["metric"] = 7.0
    run["facts"]["evidence"] = {"estimates": {"change_pct": 5, "up": 3, "down": 0}, "sector": None}
    assert check_ratings.check(run)["rating"] == "Overweight"


def test_enterprise_value_methods_use_all_cash_and_say_it_is_assumed():
    run = saved()
    valuation = run["decision_data"]["valuation"]
    valuation.update(method="ev_ebitda", basis="ebitda")
    for key in ("bear", "base", "bull"):
        valuation[key].update(metric=500_000_000, multiple=20)
    run["facts"].update(diluted_shares=100_000_000, debt=60_000_000, preferred=30_000_000,
                        minority=30_000_000, cash=100_000_000, investments=20_000_000)
    out = check_ratings.check(run)
    assert out["target"] == 100.0
    assert any("assumed" in p for p in out["problems"])


def test_withheld_share_count_falls_back_to_yahoo_then_ordinary_shares():
    run = saved()
    valuation = run["decision_data"]["valuation"]
    valuation["basis"] = "common_earnings"
    for key in ("bear", "base", "bull"):
        valuation[key].update(metric=500_000_000, multiple=20)
    run["facts"].update(diluted_shares=None, shares=50_000_000,
                        sources={"Yahoo Finance": {"diluted_shares": 100_000_000}})
    assert check_ratings.check(run)["target"] == 100.0
    run["facts"]["sources"] = {}
    assert check_ratings.check(run)["target"] == 200.0


def test_split_blocks_every_basis_but_forward_eps():
    run = saved()
    run["facts"]["reasons"] = ["post-period share split requires restatement"]
    run["decision_data"]["valuation"]["basis"] = "common_earnings"
    assert check_ratings.check(run)["upside"] is None


def test_unverified_sentences_are_shown_but_never_count(tmp_path):
    run = saved()
    run["market_report"] = "Revenue was 4.5 billion."
    run["investment_plan"] = "Revenue of 4.5 billion is unverified. Mood is unverified."
    out = check_ratings.check(run)
    assert out["problems"] == [] and len(out["unverified"]) == 1


def test_command_reads_only_the_files_it_finds_and_exits_one_on_a_problem(tmp_path):
    good, bad = saved(), saved()
    bad["decision_data"]["rating"] = "Sell"
    (tmp_path / "ABC").mkdir()
    (tmp_path / "ABC" / "run_good.json").write_text(json.dumps(good, default=str))
    (tmp_path / "run_bad.json").write_text(json.dumps({**bad, "ticker": "../../x"}, default=str))
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "scripts/check_ratings.py", str(tmp_path)], cwd=root,
                          capture_output=True, text=True)
    assert done.returncode == 1 and "ABC" in done.stdout
    assert subprocess.run([sys.executable, "scripts/check_ratings.py", str(tmp_path / "ABC")], cwd=root,
                          capture_output=True, text=True).returncode == 0


def test_missing_runs_and_empty_objects_fail(tmp_path):
    assert check_ratings.main(["check", str(tmp_path)]) == 1
    assert check_ratings.check({})["problems"]
    (tmp_path / "run_empty.json").write_text("{}")
    assert check_ratings.main(["check", str(tmp_path)]) == 1


@pytest.mark.parametrize("key,bad", [
    ("reward_risk", .01), ("start_rating", "Sell"), ("suggested_rating", "Sell"),
    ("cross_check_value", 100), ("evidence_step", None), ("weighted_value", 123.01),
])
def test_corrupt_saved_outputs_fail(key, bad):
    run = saved()
    run["run_record"]["valuation"][key] = bad
    assert check_ratings.check(run)["problems"]


def test_missing_confidence_fails():
    run = saved()
    del run["run_record"]["evidence_confidence"]
    assert any("confidence" in p for p in check_ratings.check(run)["problems"])


@pytest.mark.parametrize("base,expected", [(115, "Buy"), (110, "Overweight"), (100, "Hold"),
                                            (90, "Underweight"), (89.99, "Sell")])
def test_boundaries_use_unrounded_decimal_values(base, expected):
    run = saved()
    model = run["decision_data"]["valuation"]
    for key, price in zip(("bear", "base", "bull"), (base - 25, base, base + 25), strict=True):
        model[key].update(metric=price, multiple=1)
    calc = check_ratings._valuation(run, 0)
    assert calc["rating"] == expected
    if base == 115:
        assert calc["upside"] == 15


@pytest.mark.parametrize("change", [
    {"currency": "EUR"}, {"horizon_months": 6}, {"basis": "revenue"}, {"method": "unknown"},
    {"bear": {"metric": 180, "multiple": 1, "weight_pct": 25}},
    {"bear": {"metric": -1, "multiple": 1, "weight_pct": 25}},
])
def test_invalid_models_do_not_produce_a_target(change):
    run = saved()
    run["decision_data"]["valuation"].update(change)
    out = check_ratings.check(run)
    assert out["problems"] and out["target"] is None


def test_bank_uses_plain_book_for_peer_comparison():
    run = saved()
    run["facts"].update(industry="Banks - Regional", book_per_share=80,
                        peers={"price_book": {"n": 8, "low": 1, "high": 1.5}})
    model = run["decision_data"]["valuation"]
    model.update(method="price_tangible_book", basis="tangible_book_per_share")
    model["base"].update(metric=50, multiple=2)
    assert check_ratings.check(run)["peer"] == "inside"
    del run["facts"]["book_per_share"]
    assert check_ratings.check(run)["peer"] is None


def test_forecast_sign_is_derived_from_eps():
    run = saved()
    run["facts"]["evidence"] = {"step": 1, "estimates": {"new": 8, "old": 10, "change_pct": 20, "score": 1}}
    out = check_ratings.check(run)
    assert out["rating"] == "Overweight"
    assert any("raw EPS" in p for p in out["problems"])


def test_sector_score_is_derived_from_observations():
    run = saved()
    sector = {"points_63": 10, "points_126": 10, "score": 1,
              "closes": {"0": [90, 100], "63": [100, 100], "126": [100, 100]}}
    run["facts"]["evidence"] = {"step": 1, "sector": sector}
    out = check_ratings.check(run)
    assert out["rating"] == "Overweight"
    assert any("spread" in p for p in out["problems"])


def test_checker_flags_ignored_manager_veto():
    run = saved()
    run["decision_data"]["manager_answers"] = [{"do_not_trade": False}, {"do_not_trade": True}]
    assert any("eligible" in p for p in check_ratings.check(run)["problems"])


def test_confidence_uses_review_inputs_and_fenced_verdict():
    run = saved()
    run["facts"].update(eps_gap_pct=0, peers={"forward_pe": {"n": 8, "low": 20, "high": 24}})
    record = run["run_record"]
    record["valuation"]["peer"] = {"position": "inside"}
    record["valuation"]["independent_review"]["inputs"]["fcfe_per_share"] = [12.3, 12.3]
    record["evidence_confidence"]["level"] = "High"
    run["analyst_review"] += "\nA quoted example of severity: critical"
    assert check_ratings.check(run)["problems"] == []
    record["valuation"]["independent_review"]["inputs"]["fcfe_per_share"][1] = 4
    assert check_ratings.check(run)["problems"]


@pytest.mark.parametrize("section,key,value", [
    ("decision_data", "manager_rating", "Sell"),
    ("decision_data", "entry_status", "wait"),
    ("decision_data", "stop_loss", 110),
    ("run_record", "restricted", True),
    ("valuation", "available", False),
    ("independent_review", "reviewer", ""),
    ("independent_review", "source", ""),
    ("facts", "evidence", {"estimates": {}, "step": 0}),
    ("facts", "evidence", {"sector": {}, "step": 0}),
])
def test_inconsistent_clearance_or_record_is_detected(section, key, value):
    run = saved()
    valuation = run["run_record"]["valuation"]
    sections = {**run, "valuation": valuation, "independent_review": valuation["independent_review"]}
    sections[section][key] = value
    assert check_ratings.check(run)["problems"]


@pytest.mark.parametrize("text", [
    "**Rating**: Sell",
    "**Rating**: Buy\n\n**DO NOT TRADE**: Yes - pending",
    "**Rating**: Buy\n\n**Price Target**: 120",
    "**Rating**: Buy\n\n**Price Target**: invalid",
])
def test_display_must_agree_with_saved_data(text):
    run = saved()
    run["final_trade_decision"] = text
    assert check_ratings.check(run)["problems"]


def test_unverified_normalizes_numbers_and_keeps_sources_separate():
    run = saved()
    run.update(fundamentals_report="EPS 4.50", fact_sheet="2026 revenue 1,240.00",
               investment_plan="EPS 4.5 is unverified.\nRevenue 1240 unverified.\nUnverified 999.")
    out = check_ratings.check(run)
    assert out["unverified"] == ["EPS 4.5 is unverified.", "Revenue 1240 unverified."]
    assert not out["problems"]


def test_actual_saved_file_round_trip_with_both_evidence_sources(tmp_path):
    from unittest.mock import MagicMock

    import pandas as pd

    from tradingagents.dataflows.evidence import estimate_change, sector_strength
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    state, cfg = complete()
    state["decision_data"].update(price_target=123.0, manager_rating="Buy", rating_basis="method")
    state["final_trade_decision"] = "**Rating**: Buy\n\n**Price Target**: 123.0"
    estimates = estimate_change(pd.DataFrame({"current": [9], "90daysAgo": [10]}, index=["+1y"]), None)
    sector = sector_strength(pd.Series([100.] * 126 + [111.]), pd.Series([100.] * 127))
    state["facts"]["evidence"] = {"estimates": estimates, "sector": sector, "step": 0}
    graph = object.__new__(TradingAgentsGraph)
    graph.config = {**cfg, "results_dir": str(tmp_path)}
    graph.ticker = "ABC"
    graph.log_states_dict = {}
    graph.memory_log = MagicMock()
    graph._evaluate = MagicMock()
    graph.record_run("ABC", state["trade_date"], state)
    path = next(tmp_path.rglob("run_*.json"))
    assert check_ratings.main(["check", str(tmp_path)]) == 0
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["facts"]["evidence"]["sector"]["closes"]["63"][0] = 200
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert check_ratings.main(["check", str(tmp_path)]) == 1


def test_full_report_recomputed_from_manager_output():
    from tests.test_manager_rating import decision, run

    data, text, _, _ = run(decision("Buy", do_not_trade=False, entry_status="ready",
                                    entry_price=100, stop_loss=90, invalidation="Loss of support"))
    state = saved()
    state.update(decision_data=data, final_trade_decision=text)
    assert check_ratings.check(state)["problems"] == []
    state["final_trade_decision"] = text.replace("+23.0%", "+25.0%")
    assert any("displayed valuation" in p for p in check_ratings.check(state)["problems"])
    state["final_trade_decision"] = text.split("**Price Target**")[0]
    assert any("target missing" in p for p in check_ratings.check(state)["problems"])
