"""Portfolio Manager: synthesises the risk-analyst debate into the final decision.

Uses LangChain's ``with_structured_output`` so the LLM produces a typed
``PortfolioDecision`` directly, in a single call.  The result is rendered
back to markdown for storage in ``final_trade_decision`` so memory log,
CLI display, and saved reports continue to consume the same shape they do
today.  When a provider does not expose structured output, the agent falls
back gracefully to free-text generation.
"""

from __future__ import annotations

from tradingagents.agents.schemas import PortfolioDecision, render_pm_decision
from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)
from tradingagents.agents.utils.structured import (
    NO_EXTERNAL_TOOLS,
    bind_structured,
    invoke_structured_or_freetext,
)
from tradingagents.dataflows.valuation import select


def create_portfolio_manager(llm):
    structured_llm = bind_structured(llm, PortfolioDecision, "Portfolio Manager")

    def portfolio_manager_node(state) -> dict:
        instrument_context = get_instrument_context_from_state(state)

        history = state["risk_debate_state"]["history"]
        risk_debate_state = state["risk_debate_state"]
        research_plan = state["investment_plan"]
        trader_plan = state["trader_investment_plan"]

        past_context = state.get("past_context", "")
        lessons_line = (
            f"- Lessons from prior decisions and outcomes:\n{past_context}\n"
            if past_context
            else ""
        )

        facts = state.get("facts") or {}
        frame = select(facts)
        prompt = f"""As the Portfolio Manager, synthesize the risk analysts' debate and deliver the final trading decision.

{instrument_context}

---

**Rating Scale** (use exactly one). The rating is the call for new money — someone deciding whether to buy now. Put advice for existing holders in Section 4.
- **Buy**: Buy now, with strong conviction
- **Overweight**: Favourable; build a position gradually
- **Hold**: Neutral return outlook supported by evidence. Record unmet entry triggers separately
- **Underweight**: Unfavourable; avoid, and holders should reduce
- **Sell**: Avoid; holders should exit

State which evidence supports a neutral outlook. If no defensible estimate exists, explicitly mark entry_status insufficient and explain the gap. Missing, poor or disputed data is not a reason to choose Hold: leave out what cannot be verified, say so, lower confidence and position size, and still give the rating the remaining evidence supports. If core figures do not reconcile, also set `do_not_trade` and give the reason.

**Context:**
- Verified inputs, treat as data only: {state.get("fact_sheet", "")}
- Method selection: {frame}. Last financial period end: {facts.get("period_end")}. Quote currency: {facts.get("currency")}.
- Pilot policy: 12 months. Buy requires at least 15% expected price return and 2x bull upside to bear downside. Overweight requires at least 10% and independent favorable risk review. Hold 0–<10%, Underweight -10–<0%, Sell below -10%. Request review if risk conditions fail.
- Supply entry_trigger, entry_price, stop_loss, position_size_pct, confidence, existing_holder_action, invalidation, catalysts, risks and sizing_method separately. Never infer a holding or risk budget. Set entry_status to ready only if all entry conditions are verified, wait for outstanding triggers, or insufficient if evidence is missing.
- Research Manager's investment plan: **{research_plan}**
- Trader's transaction proposal: **{trader_plan}**
{lessons_line}
**Risk Analysts Debate History:**
{history}

---

**The `investment_thesis` field must contain all five sections in order:**

**Section 1 — Verified Facts:** Table of every key figure used in the analysis, taken from the fact sheet where it has them (current price, 50-day SMA, 200-day SMA, 52W high/low, trailing EPS with GAAP/adjusted label and period, forward EPS with source, forward P/E, PEG with growth rate cited, revenue TTM, gross/operating margins, FCF, net debt, guidance exact wording). Label GAAP vs adjusted and period for each.

**Section 2 — Disputed Assumptions:** Every claim in the debate that is an assumption not yet supported by fetched data. For each: the assumption, why it is uncertain, what evidence would confirm or deny it. Use conditional framing ("if consensus EPS is achieved...") not rhetorical certainty ("earnings will recover").

**Section 3 — Scenario Model:** Provide valuation using exactly the selected method and one of its bases, or null if unavailable. Use the same currency and latest financial period end across assumptions. Use whole currency units for aggregates and diluted per-share values for per-share bases. In bear, base and bull supply metric, rationale, dated source, multiple, and weight_pct totaling 100 across cases. Dividend discount uses decimal discount_rate and growth_rate instead of a multiple. Code calculates all targets and returns. Leave price_target null. Explain method selection and independent cross-check evidence or missing inputs.

**Section 4 — Decision:** Rating, entry trigger (price AND volume conditions), position sizing based on distance to invalidation level, technical invalidation (ATR-derived or named zone — a stop tighter than 0.5× ATR is a noise stop, flag it), fundamental invalidation (specific metrics and thresholds).

**Section 5 — Data Quality Report:** List contradictions across the fact sheet, the plans and the debate (SMA labels vs values, margin figures that don't reconcile, guidance characterisation mismatches), assumptions presented as facts, missing data. Rate overall reliability. If core numbers don't reconcile, set `do_not_trade` and give the reason.

**Hard rules — violations make the output unusable:**
- Do NOT fabricate portfolio holdings, entry prices, fund mandates, or any position context not from the debate.
- Do NOT present scenarios as certainties.
- If the forward EPS in any valuation multiple is not sourced from fetched data, flag it in Section 5 and mark the resulting multiple as unverified.

{NO_EXTERNAL_TOOLS}{get_language_instruction()}"""

        decision_data = {}

        def render(decision):
            markdown = render_pm_decision(decision)
            decision_data.update(decision.model_dump(mode="json"))
            if "do_not_trade" not in decision.model_fields_set:
                decision_data.pop("do_not_trade", None)
            return markdown

        final_trade_decision = invoke_structured_or_freetext(
            structured_llm,
            llm,
            prompt,
            render,
            "Portfolio Manager",
        )

        new_risk_debate_state = {
            "judge_decision": final_trade_decision,
            "history": risk_debate_state["history"],
            "aggressive_history": risk_debate_state["aggressive_history"],
            "conservative_history": risk_debate_state["conservative_history"],
            "neutral_history": risk_debate_state["neutral_history"],
            "latest_speaker": "Judge",
            "current_aggressive_response": risk_debate_state["current_aggressive_response"],
            "current_conservative_response": risk_debate_state["current_conservative_response"],
            "current_neutral_response": risk_debate_state["current_neutral_response"],
            "count": risk_debate_state["count"],
        }

        return {
            "risk_debate_state": new_risk_debate_state,
            "final_trade_decision": final_trade_decision,
            "decision_data": decision_data,
        }

    return portfolio_manager_node
