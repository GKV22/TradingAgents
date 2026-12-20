import pytest

from tests.test_integration_review import complete
from tradingagents.integrity import review
from tradingagents.reporting import committee_summary, eligibility_label
from tradingagents.validation import assess
from web.report_writer import status_line

INSIDE = {"eps_gap_pct": .5, "peers": {"forward_pe": {"n": 8, "median": 22, "low": 20, "high": 25}}}


def record(reviewed=True, facts=None, **changes):
    state, config = complete()
    state["facts"].update(facts or {})
    state.update(changes)
    return review(state, assess(state, config if reviewed else None)), state


def test_high_needs_review_peers_and_matching_eps():
    def level(**k):
        return record(**k)[0]["evidence_confidence"]["level"]

    assert level(facts=INSIDE) == "High"
    assert level(facts=INSIDE, reviewed=False) == "Moderate"
    assert level(facts={**INSIDE, "eps_gap_pct": 1.1}) == "Moderate"
    assert level(facts={"eps_gap_pct": .5}) == "Moderate"


@pytest.mark.parametrize("facts,text", [
    ({"eps_gap_pct": 7.6}, "trailing EPS differs from Yahoo's by 7.6%"),
    ({"eps_gap_pct": -5.1}, "trailing EPS differs from Yahoo's by 5.1%"),
    ({"reasons": ["disputed revenue"]}, "revenue is disputed"),
    ({"reasons": ["ordinary share basis unresolved"]}, "the share count is unresolved"),
    ({"reasons": ["missing, stale or nonconsecutive reporting periods"]}, "reporting periods"),
    ({"currency": "EUR"}, "no valuation upside")])
def test_low(facts, text):
    got = record(facts={**INSIDE, **facts})[0]["evidence_confidence"]
    assert got["level"] == "Low" and text in got["reason"]


@pytest.mark.parametrize("audit", ["unreadable", "```yaml\nrun_summary: {overall_verdict: do_not_trade}\nerrors: []\n```"])
def test_a_bad_critic_review_is_low(audit):
    assert record(facts=INSIDE, analyst_review=audit)[0]["evidence_confidence"]["level"] == "Low"


def test_only_an_explicit_restriction_says_do_not_trade():
    waiting, _ = record(reviewed=False)
    assert (waiting["eligibility"], eligibility_label(waiting)) == ("blocked", "Blocked pending verification")
    state, config = complete()
    state["decision_data"].update(do_not_trade=True, do_not_trade_reason="Cash differs")
    assert eligibility_label(review(state, assess(state, config))) == "DO NOT TRADE"
    assert eligibility_label({"eligibility": "blocked"}) == "DO NOT TRADE"      # saved before this change


def test_the_four_lines_come_first():
    state = {"run_record": {"rating": "Sell", "eligibility": "blocked", "restricted": False,
                            "rating_basis": "method", "valuation": {"expected_pct": -19.4},
                            "evidence_confidence": {"level": "Low", "reason":
                                                    "trailing EPS differs from Yahoo's by 7.6%"}}}
    assert committee_summary(state).split("\n\n")[:4] == [
        "**Investment rating:** Sell", "**Valuation upside:** -19.4% (12 months)",
        "**Evidence confidence:** Low: trailing EPS differs from Yahoo's by 7.6%",
        "**Trading eligibility:** Blocked pending verification"]


def test_an_unchecked_rating_says_so():
    state = {"run_record": {"rating": "Hold", "eligibility": "blocked", "restricted": False,
                            "rating_basis": "unchecked", "unchecked_reason": "no supported method"}}
    lines = committee_summary(state).split("\n\n")
    assert lines[0] == "**Investment rating:** Hold (not checked against a valuation: no supported method)"
    assert lines[1] == "**Valuation upside:** Not available: no supported method"


def test_a_plain_text_decision_is_unchecked():
    got, state = record(decision_data={})
    assert got["rating_basis"] == "unchecked" and got["unchecked_reason"]
    assert "not checked against a valuation" in committee_summary({**state, "run_record": got})


def test_a_run_saved_before_this_change_still_renders():
    old = {"rating": "Hold", "eligibility": "blocked", "valuation": {"expected_pct": 5.0}}
    assert committee_summary({"run_record": old}).split("\n\n")[:4] == [
        "**Investment rating:** Hold", "**Valuation upside:** +5.0% (12 months)",
        "**Evidence confidence:** Not recorded", "**Trading eligibility:** DO NOT TRADE"]


def test_a_pending_block_is_not_badged_complete():
    assert "Complete" not in status_line("Buy — Blocked pending verification")


def test_a_run_that_is_not_its_own_stays_do_not_trade(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from tradingagents.graph.trading_graph import TradingAgentsGraph
    state, cfg = complete()
    g = object.__new__(TradingAgentsGraph)
    g.config = {**cfg, "results_dir": str(tmp_path)}
    g.log_states_dict = {}
    g.memory_log = MagicMock()
    g.record_run("DEF", state["trade_date"], state)
    got = state["run_record"]
    assert got["error"] == "Run identity mismatch" and got["restricted"] is True
    assert eligibility_label(got) == "DO NOT TRADE"
