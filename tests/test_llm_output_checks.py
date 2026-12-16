"""Replies cut off at the output limit, or empty, must say so in the text.

Every provider's chat class passes its reply through ``normalize_content``, so
a note added there reaches the report whichever agent produced the reply.
"""

import pytest
from langchain_core.messages import AIMessage

from tradingagents.llm_clients.base_client import normalize_content
from tradingagents.llm_clients.factory import create_llm_client

CUT = "cut off"


@pytest.mark.unit
@pytest.mark.parametrize("metadata", [
    {"finish_reason": "length"},                                       # OpenAI chat completions
    {"status": "incomplete",
     "incomplete_details": {"reason": "max_output_tokens"}},           # OpenAI Responses API
    {"stop_reason": "max_tokens"},                                     # Anthropic
    {"finish_reason": "MAX_TOKENS"},                                   # Google Gemini
    {"stopReason": "max_tokens"},                                      # Bedrock Converse
])
def test_reply_cut_off_at_the_output_limit_says_so(metadata):
    msg = normalize_content(AIMessage(content="The valuation rests on", response_metadata=metadata))
    assert msg.content.startswith("The valuation rests on")
    assert CUT in msg.content.lower()


@pytest.mark.unit
@pytest.mark.parametrize("metadata", [
    {"finish_reason": "stop"}, {"stop_reason": "end_turn"}, {"status": "completed"},
    {"finish_reason": "STOP"}, {},
])
def test_complete_reply_is_left_alone(metadata):
    msg = normalize_content(AIMessage(content="Full answer.", response_metadata=metadata))
    assert msg.content == "Full answer."


@pytest.mark.unit
def test_cut_off_list_content_is_joined_then_marked():
    msg = normalize_content(AIMessage(
        content=[{"type": "reasoning", "summary": []}, {"type": "text", "text": "Partial"}],
        response_metadata={"status": "incomplete"}))
    assert msg.content.startswith("Partial") and CUT in msg.content.lower()


@pytest.mark.unit
def test_empty_reply_says_no_text_came_back():
    msg = normalize_content(AIMessage(content="", response_metadata={"finish_reason": "stop"}))
    assert "no text" in msg.content.lower()


@pytest.mark.unit
def test_tool_call_without_text_is_not_marked_empty():
    msg = normalize_content(AIMessage(
        content="", tool_calls=[{"name": "get_stock_data", "args": {}, "id": "1"}]))
    assert msg.content == ""


@pytest.mark.unit
def test_claude_model_unknown_to_langchain_is_not_capped_at_4096_tokens():
    # LangChain falls back to 4,096 output tokens for a model it has no
    # profile for, which cuts a Portfolio Manager report short.
    llm = create_llm_client(provider="anthropic", model="claude-fable-5-2",
                            api_key="placeholder").get_llm()
    assert llm.max_tokens >= 32000


@pytest.mark.unit
def test_known_claude_model_keeps_its_profile_limit():
    from langchain_anthropic import ChatAnthropic

    llm = create_llm_client(provider="anthropic", model="claude-opus-5-5",
                            api_key="placeholder").get_llm()
    # The installed langchain-anthropic decides the profile limit (128,000 for
    # this model in recent releases, 4,096 in releases that predate it): a
    # higher limit is kept, a lower one is raised to the floor.
    profile_limit = ChatAnthropic(model="claude-opus-5-5", api_key="placeholder").max_tokens
    assert llm.max_tokens == max(profile_limit, 32000)
