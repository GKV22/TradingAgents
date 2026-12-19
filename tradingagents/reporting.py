"""Reusable report-tree writer shared by the CLI and the programmatic API.

Writes a run's per-section markdown (analysts, research, trading, risk,
portfolio) plus a consolidated ``complete_report.md`` under ``save_path``. The
CLI and ``TradingAgentsGraph.save_reports`` both call this, so a headless / API
run produces the same on-disk report tree a CLI run does.
"""

from datetime import datetime
from pathlib import Path


def write_report_tree(final_state: dict, ticker: str, save_path) -> Path:
    """Save a completed run's reports to ``save_path``; return the complete-report path."""
    save_path = Path(save_path)
    save_path.mkdir(parents=True, exist_ok=True)
    from tradingagents.privacy import redact

    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return redact(value) if isinstance(value, str) else value

    final_state = clean(final_state)
    sections = []
    if final_state.get("run_record"):
        summary = committee_summary(final_state)
        sections.append("## Investment committee summary\n\n" + summary)
        (save_path / "summary.md").write_text(summary, encoding="utf-8")

    # 1. Analysts
    analysts_dir = save_path / "1_analysts"
    analyst_parts = []
    if final_state.get("market_report"):
        analysts_dir.mkdir(exist_ok=True)
        (analysts_dir / "market.md").write_text(final_state["market_report"], encoding="utf-8")
        analyst_parts.append(("Market Analyst", final_state["market_report"]))
    if final_state.get("sentiment_report"):
        analysts_dir.mkdir(exist_ok=True)
        (analysts_dir / "sentiment.md").write_text(final_state["sentiment_report"], encoding="utf-8")
        analyst_parts.append(("Sentiment Analyst", final_state["sentiment_report"]))
    if final_state.get("news_report"):
        analysts_dir.mkdir(exist_ok=True)
        (analysts_dir / "news.md").write_text(final_state["news_report"], encoding="utf-8")
        analyst_parts.append(("News Analyst", final_state["news_report"]))
    if final_state.get("fundamentals_report"):
        analysts_dir.mkdir(exist_ok=True)
        (analysts_dir / "fundamentals.md").write_text(final_state["fundamentals_report"], encoding="utf-8")
        analyst_parts.append(("Fundamentals Analyst", final_state["fundamentals_report"]))
    if analyst_parts:
        content = "\n\n".join(f"### {name}\n{text}" for name, text in analyst_parts)
        sections.append(f"## I. Analyst Team Reports\n\n{content}")

    # 2. Research
    if final_state.get("investment_debate_state"):
        research_dir = save_path / "2_research"
        debate = final_state["investment_debate_state"]
        research_parts = []
        if debate.get("bull_history"):
            research_dir.mkdir(exist_ok=True)
            (research_dir / "bull.md").write_text(debate["bull_history"], encoding="utf-8")
            research_parts.append(("Bull Researcher", debate["bull_history"]))
        if debate.get("bear_history"):
            research_dir.mkdir(exist_ok=True)
            (research_dir / "bear.md").write_text(debate["bear_history"], encoding="utf-8")
            research_parts.append(("Bear Researcher", debate["bear_history"]))
        if debate.get("judge_decision"):
            research_dir.mkdir(exist_ok=True)
            (research_dir / "manager.md").write_text(debate["judge_decision"], encoding="utf-8")
            research_parts.append(("Research Manager", debate["judge_decision"]))
        if research_parts:
            content = "\n\n".join(f"### {name}\n{text}" for name, text in research_parts)
            sections.append(f"## II. Research Team Decision\n\n{content}")

    # 3. Trading
    if final_state.get("trader_investment_plan"):
        trading_dir = save_path / "3_trading"
        trading_dir.mkdir(exist_ok=True)
        (trading_dir / "trader.md").write_text(final_state["trader_investment_plan"], encoding="utf-8")
        sections.append(f"## III. Trading Team Plan\n\n### Trader\n{final_state['trader_investment_plan']}")

    # 4. Risk Management
    if final_state.get("risk_debate_state"):
        risk_dir = save_path / "4_risk"
        risk = final_state["risk_debate_state"]
        risk_parts = []
        if risk.get("aggressive_history"):
            risk_dir.mkdir(exist_ok=True)
            (risk_dir / "aggressive.md").write_text(risk["aggressive_history"], encoding="utf-8")
            risk_parts.append(("Aggressive Analyst", risk["aggressive_history"]))
        if risk.get("conservative_history"):
            risk_dir.mkdir(exist_ok=True)
            (risk_dir / "conservative.md").write_text(risk["conservative_history"], encoding="utf-8")
            risk_parts.append(("Conservative Analyst", risk["conservative_history"]))
        if risk.get("neutral_history"):
            risk_dir.mkdir(exist_ok=True)
            (risk_dir / "neutral.md").write_text(risk["neutral_history"], encoding="utf-8")
            risk_parts.append(("Neutral Analyst", risk["neutral_history"]))
        if risk_parts:
            content = "\n\n".join(f"### {name}\n{text}" for name, text in risk_parts)
            sections.append(f"## IV. Risk Management Team Decision\n\n{content}")

        # 5. Portfolio Manager
        if risk.get("judge_decision"):
            portfolio_dir = save_path / "5_portfolio"
            portfolio_dir.mkdir(exist_ok=True)
            (portfolio_dir / "decision.md").write_text(risk["judge_decision"], encoding="utf-8")
            sections.append(f"## V. Portfolio Manager Decision\n\n### Portfolio Manager\n{risk['judge_decision']}")

    for title, key in (("Independent review", "analyst_review"), ("Evidence", "fact_sheet")):
        if final_state.get(key):
            sections.append(f"## {title}\n\n{final_state[key]}")

    # Write consolidated report
    header = f"# Trading Analysis Report: {ticker}\n\nGenerated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    (save_path / "complete_report.md").write_text(header + "\n\n".join(sections), encoding="utf-8")
    return save_path / "complete_report.md"


def committee_summary(state: dict) -> str:
    """Use the exact recorded decision and calculated values, never a second model."""
    from tradingagents.privacy import redact

    record = state.get("run_record") or {}
    pm = state.get("decision_data") or {}
    valuation = record.get("valuation") or {}
    facts = state.get("facts") or {}
    targets = valuation.get("targets") or {}
    label = {"eligible": "Eligible for review", "blocked": "DO NOT TRADE"}.get(
        record.get("eligibility"), "Manual review required")
    lines = [
        f"**{record.get('rating', 'Unknown')} · {label}**",
        f"{state.get('company_of_interest', '')} · {state.get('trade_date', '')} · Run {record.get('run_id', 'unrecorded')}",
    ]
    lines.extend(f"- {reason}" for reason in record.get("reasons", []))
    if record.get("error"):
        lines.append(str(record["error"]))

    def field(title, value, suffix=""):
        if value is not None and value != "":
            formatted = f"{value:,.2f}" if type(value) is float else str(value)
            lines.append(f"**{title}** {formatted}{suffix}")

    if record.get("view_basis") == "unverified_hold":
        lines.append("**Hold is unverified.** Evidence does not establish a neutral return outlook.")
    field("New capital", record.get("entry_status", "insufficient"))
    field("Existing holders", pm.get("existing_holder_action"))
    field("Thesis", pm.get("executive_summary"))
    field("Reference price", facts.get("price"), " " + (facts.get("currency") or "currency unverified"))
    field("Price date", facts.get("price_date"))
    field("Method", valuation.get("method"))
    field("Horizon", valuation.get("horizon_months"), " months")
    for name in ("bear", "base", "bull"):
        field(name.title(), targets.get(name))
    field("Weighted value", valuation.get("weighted_value"))
    field("Expected price return", valuation.get("expected_pct"), "%")
    field("Reward / risk", valuation.get("reward_risk"), "×")
    field("Independent estimate", valuation.get("cross_check_value"))
    for title, key in (("Entry condition", "entry_trigger"), ("Entry price", "entry_price"),
                       ("Stop", "stop_loss"), ("Catalysts", "catalysts"), ("Risks", "risks"),
                       ("Invalidation", "invalidation"), ("Confidence", "confidence")):
        field(title, pm.get(key))
    field("Critic", record.get("verdict", "unavailable"))
    if facts.get("gaps"):
        field("Evidence gaps", " · ".join(map(str, facts["gaps"])))
    metrics = record.get("execution_metrics") or []
    if metrics:
        field("Model calls", sum(m.get("llm_calls", 0) for m in metrics))
        costs = [m.get("cost_usd") for m in metrics if m.get("llm_calls")]
        field("Model cost", f"USD {sum(costs):.4f}" if costs and None not in costs else "unknown")
    return redact("\n\n".join(lines))
