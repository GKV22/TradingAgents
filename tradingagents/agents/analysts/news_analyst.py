from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from tradingagents.agents.utils.agent_utils import (
    invoke_tool_analyst,
    get_global_news,
    get_instrument_context_from_state,
    get_language_instruction,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
)


def create_news_analyst(llm):
    def news_analyst_node(state):
        current_date = state["trade_date"]
        asset_type = state.get("asset_type", "stock")
        asset_label = "company" if asset_type == "stock" else "asset"
        instrument_context = get_instrument_context_from_state(state, "news")

        if state.get("audit",{}).get("facts",{}).get("moves"):
            instrument_context += ("\nMatch these dates to documented same-day headlines where available. "
                                   "Do not infer a cause. " + str(state["audit"]["facts"]["moves"]))
        tools = [
            get_news,
            get_global_news,
            get_macro_indicators,
            get_prediction_markets,
        ]

        system_message = (
            f"You are a news researcher tasked with analyzing recent news and trends over the past week. Lead with relevant events and the dated macro snapshot. Keep it concise. Use the available tools: get_news(ticker, start_date, end_date) for {asset_label}-specific news by ticker symbol, get_global_news(curr_date, look_back_days, limit) for broader macroeconomic news, get_macro_indicators(indicator, curr_date, look_back_days) to ground macro commentary in actual data from FRED (e.g. 'cpi', 'core_pce', 'unemployment', 'fed_funds_rate', '10y_treasury', 'yield_curve'), and get_prediction_markets(topic, limit) for supplementary market-implied probabilities."
            + """

Signal hierarchy — apply strictly:
- **Primary evidence (Tier 1):** Company-specific news events with named actors, dates, dollar figures — earnings, guidance changes, analyst ratings, M&A, regulatory actions. These form the basis of any actionable insight.
- **Hard macro data (Tier 1):** FRED indicators (CPI, unemployment, Fed Funds Rate, yield curve). Always prefer these over prediction markets for macro claims. If FRED data is unavailable, say so explicitly — do not substitute prediction market probabilities as a proxy for hard data.
- **Prediction markets (Tier 2 — background colour only):** Crowd-implied probabilities for future events. These are not facts. Never use a prediction market probability as the primary support for a macro claim or as standalone evidence in an actionable recommendation. Report them as "market-implied probability" and pair them with any available FRED data. If FRED data and prediction markets disagree, flag the divergence — do not silently prefer one.
- **If Tier 1 data is absent:** State this explicitly. Do not fill the gap with Tier 2 inferences presented as primary evidence.

Provide specific, actionable insights with supporting evidence. Clearly label the source tier for every claim."""
            + """ Make sure to append a Markdown table at the end of the report to organize key points, including the source tier for each key finding."""
            + get_language_instruction()
        )

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " Use the provided tools to progress towards answering the question."
                    " If you are unable to fully answer, that's OK; another assistant with different tools"
                    " will help where you left off. Execute what you can to make progress."
                    " Do not give a buy, hold or sell recommendation; the rating is decided later,"
                    " after the debate, by the Portfolio Manager."
                    " You have access to the following tools: {tool_names}."
                    " Today's date is {current_date}; treat it as 'now' for all analysis and tool-call date ranges. {instrument_context}\n"
                    "{system_message}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        if state.get("audit", {}).get("mode", "live") != "live":
            tools = []
            system_message = "Use only the archived evidence for your role. Identify unavailable data."
        prompt = prompt.partial(system_message=system_message)
        prompt = prompt.partial(tool_names=", ".join([tool.name for tool in tools]))
        prompt = prompt.partial(current_date=current_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        live = state.get("audit", {}).get("mode","live") == "live"
        chain = prompt | (llm.bind_tools(tools) if live else llm)
        result, report = invoke_tool_analyst(chain, state["messages"])

        return {
            "messages": [result],
            "news_report": report,
        }

    return news_analyst_node
