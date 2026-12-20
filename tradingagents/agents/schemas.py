"""Pydantic schemas used by agents that produce structured output.

The framework's primary artifact is still prose: each agent's natural-language
reasoning is what users read in the saved markdown reports and what the
downstream agents read as context.  Structured output is layered onto the
three decision-making agents (Research Manager, Trader, Portfolio Manager)
so that:

- Their outputs follow consistent section headers across runs and providers
- Each provider's native structured-output mode is used (json_schema for
  OpenAI/xAI, response_schema for Gemini, tool-use for Anthropic)
- Schema field descriptions become the model's output instructions, freeing
  the prompt body to focus on context and the rating-scale guidance
- A render helper turns the parsed Pydantic instance back into the same
  markdown shape the rest of the system already consumes, so display,
  memory log, and saved reports keep working unchanged
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

# LLMs sometimes write a placeholder string ("None", "N/A", ...) into an optional
# numeric field instead of omitting it. Coerce those to None so the structured
# call validates instead of erroring (#1058). Pydantic still parses real numeric
# strings ("189.5") to float.
_NULLISH_FLOAT = {"", "none", "n/a", "na", "null", "nil", "-", "tbd", "unknown"}


def _coerce_optional_float(value):
    if isinstance(value, str) and value.strip().lower() in _NULLISH_FLOAT:
        return None
    return value


# ---------------------------------------------------------------------------
# Shared rating types
# ---------------------------------------------------------------------------


class PortfolioRating(str, Enum):
    """5-tier rating used by the Research Manager and Portfolio Manager."""

    BUY = "Buy"
    OVERWEIGHT = "Overweight"
    HOLD = "Hold"
    UNDERWEIGHT = "Underweight"
    SELL = "Sell"


class TraderAction(str, Enum):
    """3-tier transaction direction used by the Trader.

    The Trader's job is to translate the Research Manager's investment plan
    into a concrete transaction proposal: should the desk execute a Buy, a
    Sell, or sit on Hold this round.  Position sizing and the nuanced
    Overweight / Underweight calls happen later at the Portfolio Manager.
    """

    BUY = "Buy"
    HOLD = "Hold"
    SELL = "Sell"


# ---------------------------------------------------------------------------
# Research Manager
# ---------------------------------------------------------------------------


class ResearchPlan(BaseModel):
    """Structured investment plan produced by the Research Manager.

    Hand-off to the Trader: the recommendation pins the directional view,
    the rationale captures which side of the bull/bear debate carried the
    argument, and the strategic actions translate that into concrete
    instructions the trader can execute against.
    """

    rationale: str = Field(
        description=(
            "Conversational summary of the key points from both sides of the "
            "debate, ending with which arguments led to the recommendation. "
            "Speak naturally, as if to a teammate."
        ),
    )
    recommendation: PortfolioRating = Field(
        description=(
            "The investment recommendation. Exactly one of Buy / Overweight / "
            "Hold / Underweight / Sell. Reserve Hold for situations where the "
            "evidence on both sides is genuinely balanced; otherwise commit to "
            "the side with the stronger arguments."
        ),
    )
    strategic_actions: str = Field(
        description=(
            "Concrete steps for the trader to implement the recommendation, "
            "including position sizing guidance consistent with the rating."
        ),
    )


def render_research_plan(plan: ResearchPlan) -> str:
    """Render a ResearchPlan to markdown for storage and the trader's prompt context."""
    return "\n".join(
        [
            f"**Recommendation**: {plan.recommendation.value}",
            "",
            f"**Rationale**: {plan.rationale}",
            "",
            f"**Strategic Actions**: {plan.strategic_actions}",
        ]
    )


# ---------------------------------------------------------------------------
# Trader
# ---------------------------------------------------------------------------


class TraderProposal(BaseModel):
    """Structured transaction proposal produced by the Trader.

    The trader reads the Research Manager's investment plan and the analyst
    reports, then turns them into a concrete transaction: what action to
    take, the reasoning that justifies it, and the practical levels for
    entry, stop-loss, and sizing.
    """

    action: TraderAction = Field(
        description="The transaction direction. Exactly one of Buy / Hold / Sell.",
    )
    reasoning: str = Field(
        description=(
            "The case for this action, anchored in the research plan and the "
            "fact sheet. Two to four sentences."
        ),
    )
    entry_price: float | None = Field(
        default=None,
        description="Optional entry price target in the instrument's quote currency.",
    )
    stop_loss: float | None = Field(
        default=None,
        description="Optional stop-loss price in the instrument's quote currency.",
    )
    position_sizing: str | None = Field(
        default=None,
        description="Optional sizing guidance, e.g. '5% of portfolio'.",
    )

    # Set when the model's entry/stop levels were dropped as inconsistent.
    _level_warning: str | None = PrivateAttr(default=None)

    @field_validator("entry_price", "stop_loss", mode="before")
    @classmethod
    def _nullish_float_to_none(cls, v):
        return _coerce_optional_float(v)

    @model_validator(mode="after")
    def _drop_inconsistent_levels(self):
        """Never pass through levels that cannot be executed as stated.

        A non-positive price, or a stop on the wrong side of the entry (a
        Buy/Hold entry is a long entry: stop must be below it; a Sell stop must
        be above it), is LLM output that would misfire as an order. Drop both
        levels and record why, rather than failing the structured call.
        """
        entry, stop = self.entry_price, self.stop_loss
        problem = None
        if any(v is not None and v <= 0 for v in (entry, stop)):
            problem = "a non-positive price"
        elif entry is not None and stop is not None:
            if self.action == TraderAction.SELL and stop <= entry:
                problem = f"a Sell stop ({stop}) at or below entry ({entry})"
            elif self.action != TraderAction.SELL and stop >= entry:
                problem = f"a long stop ({stop}) at or above entry ({entry})"
        if problem:
            self._level_warning = (
                f"Entry/stop levels removed: the model proposed {problem}. "
                "Set levels from the market report before acting."
            )
            self.entry_price = None
            self.stop_loss = None
        return self


def render_trader_proposal(proposal: TraderProposal) -> str:
    """Render a TraderProposal to markdown.

    The trailing ``FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL**`` line is
    preserved for backward compatibility with the analyst stop-signal text
    and any external code that greps for it.
    """
    parts = [
        f"**Action**: {proposal.action.value}",
        "",
        f"**Reasoning**: {proposal.reasoning}",
    ]
    if proposal.entry_price is not None:
        parts.extend(["", f"**Entry Price**: {proposal.entry_price}"])
    if proposal.stop_loss is not None:
        parts.extend(["", f"**Stop Loss**: {proposal.stop_loss}"])
    if proposal._level_warning:
        parts.extend(["", f"**Level Check**: {proposal._level_warning}"])
    if proposal.position_sizing:
        parts.extend(["", f"**Position Sizing**: {proposal.position_sizing}"])
    parts.extend(
        [
            "",
            f"FINAL TRANSACTION PROPOSAL: **{proposal.action.value.upper()}**",
        ]
    )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Portfolio Manager
# ---------------------------------------------------------------------------


class ScenarioInputs(BaseModel):
    """Analyst assumptions. Monetary totals are whole units, never millions."""
    metric: float = Field(strict=True)
    weight_pct: float = Field(strict=True)
    multiple: float | None = Field(default=None, strict=True)
    discount_rate: float | None = Field(default=None, strict=True)
    growth_rate: float | None = Field(default=None, strict=True)
    rationale: str = Field(description="Explain the metric, multiple or rates and probability.")
    source: str = Field(description="Cite dated evidence supporting the assumptions.")


class ValuationInputs(BaseModel):
    """One common basis, currency, share basis and target period across all three scenarios."""
    method: str
    basis: str
    currency: str
    period_end: str = Field(description="ISO date of last verified financial period in the frame.")
    horizon_months: int = Field(strict=True)
    selection_reason: str
    bear: ScenarioInputs
    base: ScenarioInputs
    bull: ScenarioInputs
    peer_reason: str | None = None


class PortfolioDecision(BaseModel):
    """Structured output produced by the Portfolio Manager.

    The model fills every field as part of its primary LLM call; no separate
    extraction pass is required. Field descriptions double as the model's
    output instructions, so the prompt body only needs to convey context and
    the rating-scale guidance. The scenarios come first so the model writes
    them before it commits to a rating.
    """

    valuation: ValuationInputs | None = None
    rating: PortfolioRating = Field(
        description=(
            "The final rating: the call for new money, i.e. for someone deciding "
            "whether to buy this instrument now. Exactly one of Buy / Overweight / "
            "Hold / Underweight / Sell, picked based on the analysts' debate. Advice "
            "for existing holders belongs in the Decision section, not here."
        ),
    )
    executive_summary: str = Field(
        description=(
            "Two to four sentences covering: final rating rationale, entry trigger "
            "(price level + volume condition), technical invalidation level (derived "
            "from ATR or named support zone — not an arbitrary tight stop), and "
            "fundamental invalidation criteria (e.g. 'Q2 margins below X%')."
        ),
    )
    investment_thesis: str = Field(
        description=(
            "Must follow this exact five-section structure in markdown. Use markdown "
            "pipe tables, never HTML tags, and put each heading on its own line:\n\n"
            "## 1. Verified Facts\n"
            "A table of confirmed values, taken from the fact sheet where it has "
            "them, otherwise from the plans and the debate: "
            "current price, 50-day SMA, 200-day SMA, 52-week high/low, "
            "trailing EPS (GAAP), forward EPS (source and basis), "
            "forward P/E, PEG (with growth rate cited), revenue (TTM), "
            "gross margin, operating margin, FCF, net debt, management guidance "
            "(exact wording: raised/reiterated/cut with figures). "
            "Label each value GAAP or adjusted, and its period.\n\n"
            "## 2. Disputed Assumptions\n"
            "List every claim in the debate that is an assumption not yet proven "
            "by fetched data — e.g. margin recovery timing, forward EPS credibility, "
            "inventory resolution, TAM growth rates. For each: state the assumption, "
            "why it is uncertain, and what evidence would confirm or deny it.\n\n"
            "## 3. Scenario Model\n"
            "State the method and explain the assumptions. Supply scenario inputs in "
            "valuation. Leave all target and weighted return calculations to code.\n\n"
            "## 4. Decision\n"
            "Rating, entry trigger (specific price and volume conditions), "
            "position sizing method (reference the distance to invalidation, "
            "not a fixed percentage), technical invalidation (ATR-based or named zone, "
            "not a tight noise stop), fundamental invalidation (specific metrics and thresholds).\n\n"
            "## 5. Data Quality Report\n"
            "List any contradictions found across the fact sheet, the plans and the "
            "debate (e.g. SMA labels vs values, margin figures that do not reconcile), "
            "unverified assumptions presented as facts, missing data (FRED unavailable, "
            "no consensus EPS, etc.), and an overall reliability assessment. If core "
            "numbers do not reconcile, set the do_not_trade field and give the reason."
        ),
    )
    entry_trigger: str | None = None
    entry_status: Literal["ready", "wait", "insufficient"] = "insufficient"
    entry_price: float | None = None
    stop_loss: float | None = None
    position_size_pct: float | None = None
    existing_holder_action: str | None = None
    invalidation: str | None = None
    catalysts: str | None = None
    risks: str | None = None
    sizing_method: str | None = None
    do_not_trade: bool = Field(
        default=False,
        description=(
            "True when core figures do not reconcile, so the analysis cannot support "
            "acting on the rating. The rating still states the direction the "
            "remaining evidence points."
        ),
    )
    do_not_trade_reason: str | None = Field(
        default=None,
        description="When do_not_trade is true: which figures do not reconcile, in one or two sentences.",
    )
    price_target: float | None = Field(
        default=None,
        description="Optional target price in the instrument's quote currency.",
    )
    time_horizon: str | None = Field(
        default=None,
        description="Optional recommended holding period, e.g. '3-6 months'.",
    )

    @field_validator("price_target", mode="before")
    @classmethod
    def _nullish_float_to_none(cls, v):
        return _coerce_optional_float(v)


_HTML_TABLE = re.compile(r"(?is)<table\b.*?</table>")
_HTML_ROW = re.compile(r"(?is)<tr\b[^>]*>(.*?)</tr>")
_HTML_CELL = re.compile(r"(?is)<t([hd])\b[^>]*>(.*?)</t[hd]>")
_HTML_TAG = re.compile(r"<[^>]+>")
_INLINE_HEADING = re.compile(r"(?<=\S)[ \t]+(#{2,4} )")
_INDENTED_HEADING = re.compile(r"(?m)^[ \t]+(#{2,4} )")
# The thesis section titles are fixed by the schema, so a title followed by
# body text on the same line can be split exactly.
_TITLE_THEN_BODY = re.compile(
    r"(?m)^(#{2,4} \d\. (?:Verified Facts|Disputed Assumptions|Scenario Model|Decision"
    r"|Data Quality Report))[ \t]+(?=\S)")
_INLINE_LIST_ITEM = re.compile(r"(?<=[.!?:])[ \t]+(\d{1,2}\. )(?=[A-Z])")


def _html_table_to_markdown(match: re.Match) -> str:
    rows = []
    for row in _HTML_ROW.findall(match.group(0)):
        cells = [" ".join(_HTML_TAG.sub(" ", c).split()).replace("|", "/")
                 for _, c in _HTML_CELL.findall(row)]
        if cells:
            rows.append(cells)
    if not rows:
        return match.group(0)
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n\n" + "\n".join(lines) + "\n\n"


def tidy_markdown(text: str) -> str:
    """Make model-written markdown render: HTML tables become pipe tables and
    headings run into a paragraph get their own line. Reports render with raw
    HTML disabled, so an HTML table would otherwise print as literal tags."""
    text = _HTML_TABLE.sub(_html_table_to_markdown, text)
    text = _INLINE_HEADING.sub(r"\n\n\1", text)
    text = _INDENTED_HEADING.sub(r"\1", text)
    text = _TITLE_THEN_BODY.sub(r"\1\n\n", text)
    text = "\n".join(line if line.lstrip().startswith("|") else _INLINE_LIST_ITEM.sub(r"\n\1", line)
                     for line in text.split("\n"))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n\n[ \t]+", "\n\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _rating_audit(decision: PortfolioDecision, audit: dict) -> list[str]:
    """How the rating was set: the method's arithmetic, or why it was not checked."""
    if audit.get("rating_basis") != "method":
        reason = audit.get("unchecked_reason") or "no valuation result"
        return [f"**Rating basis**: the Portfolio Manager's rating, not checked against a "
                f"valuation ({reason})", ""]
    basis = (f"**Rating basis**: method — weighted value {audit['weighted_value']:,.2f} against "
             f"price {audit['price']:,.2f} (upside {audit['expected_pct']:+.1f}%); starting rating "
             f"{audit['start_rating']}, evidence step {audit['evidence_step']:+d}.")
    if audit.get("near_price"):
        basis += " The base case is within 3% of the price, so the valuation gives little signal."
    parts = [basis, ""]
    answers = audit.get("manager_answers")
    if answers:
        original = answers[0].get("price_target")
        if original is not None and abs(original - audit["weighted_value"]) > 0.01:
            parts += [f"**Original manager target**: {original:,.2f} conflicts with the weighted value. "
                      "Independent review required.", ""]
    manager = audit.get("manager_rating")
    if manager and manager != decision.rating.value:
        parts += [f"**Portfolio Manager's view**: {manager} — differs from the method's rating, "
                  "so the decision is not cleared for trading", ""]
    peer = audit.get("peer")
    if peer:
        inside = peer["position"] == "inside"
        line = (f"**Peer check**: base multiple {peer['multiple']:,.2f} is "
                f"{'inside' if inside else 'outside'} peer range {peer['low']:,.2f}–{peer['high']:,.2f} "
                f"({'' if inside else peer['position'] + '; '}{peer['n']} companies)")
        if not inside:
            reason = " ".join(((decision.valuation and decision.valuation.peer_reason) or "").split())
            line += f". Reason given: {reason}" if reason else ". No reason given"
        parts += [line, ""]
    return parts


def render_pm_decision(decision: PortfolioDecision, audit: dict | None = None) -> str:
    """Render a PortfolioDecision back to the markdown shape the rest of the system expects.

    Memory log, CLI display, and saved report files all read this markdown,
    so the rendered output preserves the exact section headers (``**Rating**``,
    ``**Executive Summary**``, ``**Investment Thesis**``) that downstream
    parsers and the report writers already handle. ``audit`` is what the
    rating check recorded; without one, no rating basis is printed.
    """
    parts = [f"**Rating**: {decision.rating.value}", ""]
    if decision.do_not_trade:
        reason = (decision.do_not_trade_reason or "").strip() or "core figures do not reconcile"
        # Keep the typed restriction explicit even for a one-word reason like "No".
        parts += [f"**DO NOT TRADE**: Yes — {reason}", ""]
    if audit:
        parts += _rating_audit(decision, audit)
    parts += [
        f"**Executive Summary**: {decision.executive_summary}",
        "",
        "**Investment Thesis**:",
        "",
        tidy_markdown(decision.investment_thesis),
    ]
    if decision.price_target is not None:
        parts.extend(["", f"**Price Target**: {decision.price_target}"])
    if decision.time_horizon:
        parts.extend(["", f"**Time Horizon**: {decision.time_horizon}"])
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Sentiment Analyst
# ---------------------------------------------------------------------------


class SentimentBand(str, Enum):
    """Discrete sentiment direction produced by the Sentiment Analyst.

    Six tiers keep the signal granular enough to be actionable while remaining
    small enough for every provider to map reliably from its JSON output.
    """

    BULLISH = "Bullish"
    MILDLY_BULLISH = "Mildly Bullish"
    NEUTRAL = "Neutral"
    MIXED = "Mixed"
    MILDLY_BEARISH = "Mildly Bearish"
    BEARISH = "Bearish"


class SentimentReport(BaseModel):
    """Structured sentiment report produced by the Sentiment Analyst.

    Replaces the previous free-form prose output so downstream consumers
    (dashboards, audit logs, PDF renderers, other agents) can read
    ``overall_band`` and ``overall_score`` without maintaining fragile regex
    fallbacks that drift with every model release. ``narrative`` preserves the
    rich source-by-source analysis; ``render_sentiment_report`` prepends a
    deterministic header so the saved report stays human-readable.
    """

    overall_band: SentimentBand = Field(
        description=(
            "Overall sentiment direction. Exactly one of: "
            "Bullish / Mildly Bullish / Neutral / Mixed / Mildly Bearish / Bearish. "
            "Use Mixed when sources point in clearly different directions. "
            "Use Neutral only when all sources are genuinely silent or non-committal."
        ),
    )
    overall_score: float = Field(
        ge=0.0,
        le=10.0,
        description=(
            "Numeric sentiment intensity on a 0–10 scale. "
            "0 = maximally bearish, 5 = neutral, 10 = maximally bullish. "
            "Guideline for consistency with overall_band: "
            "Bullish ~6.5–10, Mildly Bullish ~5.5–6.4, Neutral/Mixed ~4.5–5.5, "
            "Mildly Bearish ~3.5–4.4, Bearish ~0–3.4. "
            "Only the 0–10 bounds are enforced."
        ),
    )
    confidence: Literal["low", "medium", "high"] = Field(
        description=(
            "Confidence in the assessment based on data quality and sample size. "
            "Use 'low' when one or more sources returned a placeholder or fewer "
            "than 5 data points; 'medium' when data is present but sparse; "
            "'high' when all three sources returned substantive data."
        ),
    )
    narrative: str = Field(
        description=(
            "Full sentiment report covering, in order: "
            "(1) source-by-source breakdown with specific evidence (cite message "
            "counts, ratios, notable posts); "
            "(2) cross-source divergences and alignments; "
            "(3) dominant narrative themes; "
            "(4) catalysts and risks surfaced by the data; "
            "(5) a markdown table summarising key sentiment signals, their "
            "direction, source, and supporting evidence. "
            "Keep it informative and substantive: develop each section thoroughly "
            "with concrete evidence so every point adds new signal for the trader."
        ),
    )


def render_sentiment_report(report: SentimentReport) -> str:
    """Render a SentimentReport to the markdown shape the rest of the system expects.

    The structured header (band + score + confidence) is prepended to the
    narrative so the saved report is both human-readable and machine-parseable
    without regex.
    """
    return "\n".join(
        [
            f"**Overall Sentiment:** **{report.overall_band.value}** "
            f"(Score: {report.overall_score:.1f}/10)",
            f"**Confidence:** {report.confidence.capitalize()}",
            "",
            report.narrative,
        ]
    )
