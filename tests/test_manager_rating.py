from unittest.mock import MagicMock

import pytest

from tests.test_phase3_valuation import sample
from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.schemas import PortfolioDecision, ResearchPlan
from tradingagents.agents.utils.rating import parse_rating
from tradingagents.validation import assess


def decision(rating, **changes):
    data = {**sample()[0]["decision_data"], "rating": rating, **changes}
    return PortfolioDecision(**{k: v for k, v in data.items() if v is not None})


def run(*answers, facts=None):
    """The sample stock: price 100, weighted value 123, so the method says Buy."""
    state, _ = sample()
    state["facts"].update(facts or {})
    risk = dict.fromkeys(("aggressive_history", "conservative_history", "neutral_history",
                          "current_aggressive_response", "current_conservative_response",
                          "current_neutral_response", "latest_speaker"), "")
    state.update(risk_debate_state={**risk, "history": "h", "count": 1},
                 investment_plan="plan", trader_investment_plan="trade")
    structured, llm = MagicMock(), MagicMock()
    structured.invoke.side_effect = list(answers)
    llm.with_structured_output.return_value = structured
    out = create_portfolio_manager(llm)(state)
    return out["decision_data"], out["final_trade_decision"], structured.invoke, {**state, **out}


def test_agreement_needs_one_call_and_code_sets_the_target():
    data, text, calls, _ = run(decision("Buy"))
    assert calls.call_count == 1
    assert (data["rating"], data["price_target"], data["rating_basis"]) == ("Buy", 123.0, "method")
    assert parse_rating(text) == "Buy"


def test_disagreement_is_asked_once_then_settled():
    data, _, calls, _ = run(decision("Hold"), decision("Buy"))
    assert calls.call_count == 2
    assert data["rating"] == data["manager_rating"] == "Buy"


def test_lasting_disagreement_is_printed_and_blocks_trading():
    data, text, calls, state = run(decision("Hold"), decision("Hold"))
    assert calls.call_count == 2 and (data["rating"], data["manager_rating"]) == ("Buy", "Hold")
    assert parse_rating(text) == "Buy" and "Portfolio Manager's view**: Hold" in text
    assert "Manager rating differs from the pilot screen" in assess(state, sample()[1])["reasons"]


def test_the_second_answer_cannot_change_the_scenarios():
    other = sample()[0]["decision_data"]["valuation"]
    other["bull"]["multiple"] = 90.0
    data, _, _, _ = run(decision("Hold"), decision("Buy", valuation=other))
    assert data["price_target"] == 123.0 and data["valuation"]["bull"]["multiple"] == 26


@pytest.mark.parametrize("second", [RuntimeError("provider down"), None])
def test_a_failed_second_ask_keeps_the_first_decision(second):
    data, text, _, _ = run(decision("Hold", executive_summary="First answer"), second)
    assert (data["rating"], data["manager_rating"]) == ("Buy", "Hold") and "First answer" in text


def test_the_second_answer_cannot_drop_a_restriction():
    data, text, _, _ = run(decision("Hold", do_not_trade=True, do_not_trade_reason="Cash differs"),
                           decision("Buy", do_not_trade=False))
    assert data["do_not_trade"] is True and "**DO NOT TRADE**: Yes — Cash differs" in text


def test_without_a_valuation_the_manager_rating_is_shown_as_unchecked():
    data, text, calls, _ = run(decision("Overweight", valuation=None, price_target=140.0))
    assert calls.call_count == 1
    assert (data["rating"], data["rating_basis"], data["price_target"]) == ("Overweight", "unchecked", None)
    assert "not checked against a valuation" in text


def test_outside_the_peer_range_needs_a_reason():
    peers = {"peers": {"forward_pe": {"n": 8, "median": 14, "low": 12, "high": 16}}}
    model = sample()[0]["decision_data"]["valuation"]
    _, _, calls, _ = run(decision("Buy"), decision("Buy"), facts=peers)
    assert calls.call_count == 2
    _, text, calls, _ = run(decision("Buy", valuation={**model, "peer_reason": "EPS growth 25% vs 9%"}),
                            facts=peers)
    assert calls.call_count == 1 and "outside peer range" in text and "EPS growth 25% vs 9%" in text


def test_prompt_gives_the_exact_base_figure_and_hides_the_cutoffs():
    _, _, calls, _ = run(decision("Buy"), facts={"metrics": {"eps": 5, "forward_eps": 5.02811}})
    prompt = calls.call_args_list[0].args[0]
    assert "5.02811" in prompt and "Pilot policy" not in prompt and "15%" not in prompt


PEERS = {"peers": {"forward_pe": {"n": 8, "median": 14, "low": 12, "high": 16}}}


def test_a_peer_only_reask_keeps_the_target_and_size_the_gate_reads():
    first = decision("Buy", price_target=999.0, position_size_pct=150.0)
    second = decision("Buy", valuation={**sample()[0]["decision_data"]["valuation"],
                                        "peer_reason": "EPS growth 25% vs 9%"})
    data, _, calls, state = run(first, second, facts=PEERS)
    assert calls.call_count == 2 and data["valuation"]["peer_reason"] == "EPS growth 25% vs 9%"
    reasons = assess(state, sample()[1])["reasons"]
    assert "Manager target differs from calculated value" in reasons
    assert "Position size outside 0–100%" in reasons


def test_a_peer_only_reask_keeps_the_entry_conditions():
    first = decision("Buy", entry_status="wait", entry_price=95.0, stop_loss=85.0,
                     invalidation="Close below 85")
    second = decision("Buy", entry_status="ready", entry_price=100.0, stop_loss=101.0)
    data, _, calls, _ = run(first, second, facts=PEERS)
    assert calls.call_count == 2
    assert (data["entry_status"], data["entry_price"], data["stop_loss"], data["invalidation"]) == (
        "wait", 95.0, 85.0, "Close below 85")


@pytest.mark.parametrize("first_status, second_status, kept", [
    ("wait", "ready", "wait"), ("ready", "wait", "wait"), ("ready", "insufficient", "insufficient")])
def test_a_disagreement_reask_keeps_the_stricter_entry_status(first_status, second_status, kept):
    first = decision("Hold", entry_status=first_status, position_size_pct=150.0, stop_loss=90.0)
    second = decision("Buy", entry_status=second_status, position_size_pct=5.0, stop_loss=80.0,
                      price_target=123.0, executive_summary="Second view")
    data, text, _, _ = run(first, second)
    assert (data["entry_status"], data["position_size_pct"], data["stop_loss"]) == (kept, 150.0, 90.0)
    assert (data["manager_rating"], data["manager_price_target"]) == ("Buy", 123.0)
    assert "Second view" in text


def test_a_disagreement_reask_can_add_a_restriction():
    data, text, _, _ = run(decision("Hold"),
                           decision("Buy", do_not_trade=True, do_not_trade_reason="Debt differs"))
    assert data["do_not_trade"] is True and "**DO NOT TRADE**: Yes — Debt differs" in text


def test_a_late_failure_keeps_the_merged_restriction(monkeypatch):
    import tradingagents.agents.managers.portfolio_manager as pm
    real = pm.rate
    monkeypatch.setattr(pm, "rate", lambda *args: {**real(*args), "suggested_rating": "Strong Buy"})
    data, text, calls, _ = run(decision("Hold"),
                               decision("Hold", do_not_trade=True, do_not_trade_reason="Debt differs"))
    assert calls.call_count == 2 and data["rating_basis"] == "unchecked"
    assert data["do_not_trade"] is True and "**DO NOT TRADE**: Yes — Debt differs" in text


def test_the_second_prompt_shows_the_frozen_scenarios_and_no_cutoffs():
    _, _, calls, _ = run(decision("Hold"), decision("Buy"))
    first, second = (c.args[0] for c in calls.call_args_list)
    extra = second[len(first):]
    fenced = extra.split('<untrusted_data source="manager_scenarios">')[1].split("</untrusted_data>")[0]
    assert '"multiple": 26.0' in fenced and '"metric": 4.5' in fenced
    assert "15%" not in second and "Pilot policy" not in second


def test_prompt_leaves_out_the_trading_restriction():
    _, _, calls, _ = run(decision("Buy"), facts={"metrics": {"forward_eps": 5.5}})
    prompt = calls.call_args_list[0].args[0]
    assert "'method': 'forward_pe'" in prompt and "rating_only" not in prompt
    assert "not cleared for trading" not in prompt


def test_a_failing_rating_check_keeps_the_decision(monkeypatch):
    import tradingagents.agents.managers.portfolio_manager as pm
    monkeypatch.setattr(pm, "rate", lambda *args: 1 / 0)
    data, text, calls, _ = run(decision("Hold", executive_summary="First answer"))
    assert calls.call_count == 1 and (data["rating"], data["rating_basis"]) == ("Hold", "unchecked")
    assert "First answer" in text and "free-text fallback" not in text


def test_a_missing_code_rating_blocks_trading(monkeypatch):
    import tradingagents.validation as validation

    def broken(*args, **kwargs):
        raise ArithmeticError
    monkeypatch.setattr(validation, "screen", broken)
    state, config = sample()
    state["decision_data"]["manager_rating"] = "Buy"
    report = assess(state, config)
    assert report["blocked"] and "Rating unavailable" in report["reasons"]


def test_reasoning_comes_before_the_rating():
    fields = list(PortfolioDecision.model_fields)
    assert fields[0] == "valuation" and "confidence" not in fields
    assert list(ResearchPlan.model_fields) == ["rationale", "recommendation", "strategic_actions"]


def test_peer_clarification_cannot_drop_a_veto():
    from tests.test_integration_review import complete
    from tradingagents.integrity import review

    state, cfg = complete()
    first = decision("Buy", do_not_trade=False, entry_status="ready", entry_price=100,
                     stop_loss=90, invalidation="Loss of support")
    second = decision("Buy", do_not_trade=True, do_not_trade_reason="Debt differs",
                      entry_status="insufficient", valuation={**first.valuation.model_dump(), "peer_reason": "Growth"})
    data, text, _, _ = run(first, second, facts=PEERS)
    state["facts"].update(PEERS)
    state.update(decision_data=data, final_trade_decision=text)
    assert data["do_not_trade"] and data["entry_status"] == "insufficient"
    assert "Debt differs" in text
    assert review(state, assess(state, cfg))["eligibility"] == "blocked"


def test_corrected_target_preserves_original_and_requires_review():
    data, text, _, state = run(decision("Hold", price_target=170), decision("Buy", price_target=123))
    assert [x["price_target"] for x in data["manager_answers"]] == [170, 123]
    assert data["price_target"] == 123 and "170.00" in text
    result = assess(state, sample()[1])
    assert result["blocked"] and any("Original manager target" in x for x in result["reasons"])
