"""Who may issue a call, and what Hold means.

- Analysts report; they do not issue a transaction proposal. Only the Trader's
  rendered plan carries the FINAL TRANSACTION PROPOSAL line.
- Hold is a view on the evidence, not a fallback for poor data. Missing or
  disputed data lowers confidence and size (approved rule CONSOLIDATED-C03).
"""
from __future__ import annotations

import inspect
from unittest.mock import MagicMock

import pytest

import tradingagents.agents.analysts.fundamentals_analyst as fundamentals
import tradingagents.agents.analysts.market_analyst as market
import tradingagents.agents.analysts.news_analyst as news
import tradingagents.agents.analysts.sentiment_analyst as sentiment
from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
from tradingagents.agents.managers.research_manager import create_research_manager
from tradingagents.agents.schemas import (
    PortfolioDecision,
    PortfolioRating,
    ResearchPlan,
    TraderAction,
    TraderProposal,
    render_trader_proposal,
)

NO_CALL = "Do not give a buy, hold or sell recommendation"


@pytest.mark.unit
@pytest.mark.parametrize("module", [market, news, fundamentals, sentiment])
def test_analysts_are_not_asked_for_a_transaction_proposal(module):
    src = inspect.getsource(module)
    assert "FINAL TRANSACTION PROPOSAL" not in src
    assert NO_CALL in src


@pytest.mark.unit
def test_trader_plan_still_ends_with_the_transaction_proposal():
    plan = render_trader_proposal(TraderProposal(action=TraderAction.BUY, reasoning="x"))
    assert "FINAL TRANSACTION PROPOSAL: **BUY**" in plan


def _captured_prompt(make_node, result, state) -> str:
    captured = {}
    structured = MagicMock()
    structured.invoke.side_effect = lambda prompt: captured.__setitem__("prompt", prompt) or result
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    make_node(llm)(state)
    prompt = captured["prompt"]
    if isinstance(prompt, str):
        return prompt
    return "\n".join(str(m.get("content", "") if isinstance(m, dict) else getattr(m, "content", ""))
                     for m in prompt)


def _research_manager_prompt() -> str:
    return _captured_prompt(
        create_research_manager,
        ResearchPlan(recommendation=PortfolioRating.BUY, rationale="x", strategic_actions="y"),
        {"company_of_interest": "NVDA",
         "investment_debate_state": {"history": "h", "bull_history": "b", "bear_history": "r",
                                     "current_response": "", "judge_decision": "", "count": 1}})


def _portfolio_manager_prompt() -> str:
    risk = {"history": "h", "aggressive_history": "a", "conservative_history": "c",
            "neutral_history": "n", "current_aggressive_response": "",
            "current_conservative_response": "", "current_neutral_response": "",
            "latest_speaker": "Neutral", "count": 1}
    return _captured_prompt(
        create_portfolio_manager,
        PortfolioDecision(rating=PortfolioRating.HOLD, executive_summary="x", investment_thesis="y"),
        {"company_of_interest": "NVDA", "risk_debate_state": risk,
         "investment_plan": "plan", "trader_investment_plan": "trader plan"})


@pytest.mark.unit
@pytest.mark.parametrize("prompt_of", [_research_manager_prompt, _portfolio_manager_prompt])
def test_hold_is_not_the_fallback_for_poor_data(prompt_of):
    text = prompt_of()
    lowered = text.lower()
    assert "data quality is too low" not in lowered
    assert "data quality issues prevent" not in lowered
    assert "default to hold" not in lowered
    assert "not a reason to choose Hold" in text
    assert "lower confidence and position size" in text
