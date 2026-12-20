"""What agents are actually given: well-formed prompts, a readable rating, and
a visible mark when an answer came from the fallback path.

Each test names a behaviour a later reader of a report relies on.
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda

from tradingagents.agents.analysts.fundamentals_analyst import create_fundamentals_analyst
from tradingagents.agents.analysts.market_analyst import create_market_analyst
from tradingagents.agents.analysts.news_analyst import create_news_analyst
from tradingagents.agents.schemas import PortfolioDecision, PortfolioRating, render_pm_decision
from tradingagents.agents.utils.rating import is_do_not_trade, parse_rating
from tradingagents.agents.utils.structured import invoke_structured_or_freetext


class _Recorder:
    """Stands in for a chat model: records the prompt, answers with a short report."""

    def __init__(self):
        self.prompts = []

    def bind_tools(self, tools):
        def answer(prompt_value):
            self.prompts.append(prompt_value.to_messages())
            return AIMessage(content="A short report.")
        return RunnableLambda(answer)


_STATE = {
    "trade_date": "2026-12-14",
    "company_of_interest": "ABC",
    "instrument_context": "ABC Inc. (ticker ABC).",
    "fact_sheet": "## Fact sheet for ABC\n- Decision price: **$10.00**",
    "messages": [HumanMessage(content="ABC")],
}


@pytest.mark.parametrize("factory", [create_fundamentals_analyst, create_market_analyst,
                                     create_news_analyst])
def test_analyst_instructions_reach_the_model_as_plain_text(factory):
    llm = _Recorder()
    factory(llm)(dict(_STATE))
    system = llm.prompts[0][0].content
    assert "('" not in system and "\\n" not in system     # not a printed Python tuple
    assert "help where you left off" not in system           # no invitation to stop part-way


def test_rating_is_read_only_from_its_label():
    # Prose that merely contains a rating word is not a rating.
    assert parse_rating("Investors who hold the stock should wait; the company "
                        "will buy back shares.") == "Unknown"
    assert parse_rating("Analysis...\n**Rating**: Underweight\nMore.") == "Underweight"


def test_fallback_answer_is_marked_as_such():
    class _Broken:
        def invoke(self, prompt):
            raise TimeoutError("structured call timed out")

    class _Plain:
        def invoke(self, prompt):
            return AIMessage(content="**Rating**: Hold\nReasons.")

    text = invoke_structured_or_freetext(_Broken(), _Plain(), "prompt", lambda r: "", "Portfolio Manager")
    assert "free-text fallback" in text.splitlines()[0]
    assert "TimeoutError" in text
    assert parse_rating(text) == "Hold"


def _decision(**kw):
    base = {"rating": PortfolioRating("Buy"), "executive_summary": "s", "investment_thesis": "t"}
    return PortfolioDecision(**{**base, **kw})


def test_do_not_trade_is_kept_beside_the_rating():
    text = render_pm_decision(_decision(do_not_trade=True,
                                        do_not_trade_reason="net cash does not reconcile"))
    assert parse_rating(text) == "Buy"
    assert is_do_not_trade(text)
    assert "net cash does not reconcile" in text
    assert not is_do_not_trade(render_pm_decision(_decision()))


def test_rating_is_defined_for_one_reader():
    description = PortfolioDecision.model_fields["rating"].description.lower()
    assert "new money" in description


def test_next_analyst_placeholder_does_not_repeat_the_fact_sheet():
    from tradingagents.agents.utils.agent_utils import create_msg_delete

    out = create_msg_delete()(dict(_STATE, messages=[HumanMessage(content="x", id="1")]))
    placeholder = out["messages"][-1].content
    assert "Fact sheet" not in placeholder


def test_trader_is_not_told_to_use_reports_it_never_receives():
    import inspect

    from tradingagents.agents import schemas
    from tradingagents.agents.trader import trader

    assert "analysts' reports" not in inspect.getsource(trader)
    assert "analysts' reports" not in schemas.TraderProposal.model_json_schema().__repr__()
    assert "analyst reports" not in str(PortfolioDecision.model_json_schema())


def test_do_not_trade_prose_is_not_the_flag():
    # Only the line the renderer writes counts: a thesis that mentions not
    # trading, or a line saying the flag is not set, must not raise it.
    for text in ("**Rating**: Hold\n\n**Executive Summary**: x\n\nDo not trade: before the 28 January release.",
                 "**Rating**: Hold\n\n**DO-NOT-TRADE**: Not triggered; core figures reconcile.",
                 "**Rating**: Hold\n\n**DO NOT TRADE**: no — figures reconcile",
                 "**Rating**: Hold\n\n**Executive Summary**: x\n\n**DO NOT TRADE**: quoted later in the text"):
        assert not is_do_not_trade(text), text


def test_rating_label_inside_another_word_is_not_the_rating():
    text = "Operating leverage: Hold steady\n\n**Rating**: Buy"
    assert parse_rating(text) == "Buy"
