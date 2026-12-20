"""Debate prompts keep their roles and discourage repetition."""

from unittest.mock import MagicMock

from tradingagents.agents.researchers.bear_researcher import create_bear_researcher
from tradingagents.agents.researchers.bull_researcher import create_bull_researcher
from tradingagents.agents.risk_mgmt.aggressive_debator import create_aggressive_debator


def _llm():
    llm = MagicMock()
    llm.invoke.return_value.content = "arg"
    return llm


def _state(**debate):
    base = {"company_of_interest": "ZS", "market_report": "", "sentiment_report": "",
            "news_report": "", "fundamentals_report": "", "trader_investment_plan": "HOLD"}
    base["investment_debate_state"] = {"history": "", "bull_history": "", "bear_history": "",
                                       "current_response": "", "count": 0, **debate}
    base["risk_debate_state"] = {"history": "", "aggressive_history": "", "count": 0, **debate}
    return base


def _prompt(llm):
    return llm.invoke.call_args.args[0]


def test_bear_engages_and_sees_own_history():
    llm = _llm()
    create_bear_researcher(llm)(_state(bear_history="MY EARLIER BEAR POINT",
                                       current_response="BULL SAYS X"))
    p = _prompt(llm)
    assert "point by point" in p
    assert "MY EARLIER BEAR POINT" in p
    assert "BULL SAYS X" in p


def test_bull_engages_and_sees_own_history():
    llm = _llm()
    create_bull_researcher(llm)(_state(bull_history="MY EARLIER BULL POINT",
                                       current_response="BEAR SAYS Y"))
    p = _prompt(llm)
    assert "point by point" in p
    assert "MY EARLIER BULL POINT" in p
    assert "BEAR SAYS Y" in p


def test_bull_opening_round_makes_case_outright():
    llm = _llm()
    create_bull_researcher(llm)(_state())
    p = _prompt(llm)
    assert "You open the debate" in p
    assert "point by point" not in p


def test_aggressive_advocates_upside():
    llm = _llm()
    create_aggressive_debator(llm)(_state())
    p = _prompt(llm)
    assert "Aggressive Risk Analyst" in p
    assert "not advocacy" not in p
    assert "Probability weight" in p  # full scenario table on first round


def test_aggressive_does_not_repeat_table_in_later_rounds():
    llm = _llm()
    create_aggressive_debator(llm)(_state(aggressive_history="Aggressive Analyst: table..."))
    p = _prompt(llm)
    assert "Do NOT repeat it" in p
    assert "Probability weight" not in p


def test_every_risk_analyst_sees_all_four_analyst_reports():
    from tradingagents.agents.risk_mgmt.conservative_debator import create_conservative_debator
    from tradingagents.agents.risk_mgmt.neutral_debator import create_neutral_debator

    reports = {"market_report": "MARKET-REPORT", "sentiment_report": "SENTIMENT-REPORT",
               "news_report": "NEWS-REPORT", "fundamentals_report": "FUNDAMENTALS-REPORT"}
    for create in (create_aggressive_debator, create_conservative_debator,
                   create_neutral_debator):
        llm = _llm()
        create(llm)({**_state(), **reports})
        p = _prompt(llm)
        missing = [text for text in reports.values() if text not in p]
        assert not missing, f"{create.__name__} prompt lacks {missing}"


# ── How turns are recorded ─────────────────────────────────────────────────

import pytest  # noqa: E402

from tradingagents.agents.risk_mgmt.conservative_debator import create_conservative_debator  # noqa: E402
from tradingagents.agents.risk_mgmt.neutral_debator import create_neutral_debator  # noqa: E402
from tradingagents.agents.utils.agent_utils import append_turn  # noqa: E402


def test_append_turn_puts_each_turn_under_its_own_heading():
    first = append_turn("", "Bull Analyst", "# The case\nRevenue is growing.")
    assert first == "### Bull Analyst\n\n# The case\nRevenue is growing."
    both = append_turn(first, "Bear Analyst", "## Rebuttal\nGrowth is priced in.\n")
    assert both == first + "\n\n### Bear Analyst\n\n## Rebuttal\nGrowth is priced in."


@pytest.mark.parametrize("make, state_key, own_key, speaker", [
    (create_bull_researcher, "investment_debate_state", "bull_history", "Bull Analyst"),
    (create_bear_researcher, "investment_debate_state", "bear_history", "Bear Analyst"),
    (create_aggressive_debator, "risk_debate_state", "aggressive_history", "Aggressive Analyst"),
    (create_conservative_debator, "risk_debate_state", "conservative_history", "Conservative Analyst"),
    (create_neutral_debator, "risk_debate_state", "neutral_history", "Neutral Analyst"),
])
def test_turn_that_opens_with_a_heading_keeps_it_at_line_start(make, state_key, own_key, speaker):
    llm = MagicMock()
    llm.invoke.return_value.content = "# My case\nBody."
    out = make(llm)(_state(history="### Someone\n\nEarlier turn."))[state_key]
    expected = f"### {speaker}\n\n# My case\nBody."
    assert out["history"] == "### Someone\n\nEarlier turn.\n\n" + expected
    assert out[own_key] == expected
    # A heading glued to the speaker label ("Bear Analyst: # My case") prints as text.
    assert "Analyst: #" not in out["history"]


def test_debate_routing_still_sees_who_spoke_last():
    llm = MagicMock()
    llm.invoke.return_value.content = "# My case"
    bull = create_bull_researcher(llm)(_state())["investment_debate_state"]
    bear = create_bear_researcher(llm)(_state())["investment_debate_state"]
    assert bull["current_response"].startswith("Bull")   # conditional_logic routes on this
    assert bear["current_response"].startswith("Bear")
