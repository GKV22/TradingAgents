import functools
import logging
from collections.abc import Mapping
from typing import Any

import yfinance as yf
from langchain_core.messages import HumanMessage, RemoveMessage

# Import tools from separate utility files
from tradingagents.agents.utils.core_stock_tools import get_stock_data
from tradingagents.agents.utils.fundamental_data_tools import (
    get_balance_sheet,
    get_cashflow,
    get_fundamentals,
    get_income_statement,
)
from tradingagents.agents.utils.macro_data_tools import get_macro_indicators
from tradingagents.agents.utils.market_data_validation_tools import get_verified_market_snapshot
from tradingagents.agents.utils.news_data_tools import (
    get_global_news,
    get_insider_transactions,
    get_news,
)
from tradingagents.agents.utils.prediction_markets_tools import get_prediction_markets
from tradingagents.agents.utils.technical_indicators_tools import get_indicators

# Public surface: the data tools are imported here so agents and the graph
# import them from one place, plus the instrument/language helpers defined below.
__all__ = [
    "get_stock_data",
    "get_indicators",
    "get_fundamentals",
    "get_balance_sheet",
    "get_cashflow",
    "get_income_statement",
    "get_news",
    "get_global_news",
    "get_insider_transactions",
    "get_macro_indicators",
    "get_prediction_markets",
    "get_verified_market_snapshot",
    "build_instrument_context",
    "resolve_instrument_identity",
    "get_instrument_context_from_state",
    "get_language_instruction",
    "create_msg_delete",
]

logger = logging.getLogger(__name__)


def get_language_instruction() -> str:
    """Return a prompt instruction for the configured output language.

    Returns empty string when English (default), so no extra tokens are used.
    Applied to every agent whose output reaches the saved report —
    analysts, researchers, debaters, research manager, trader, and
    portfolio manager — so a non-English run produces a fully localized
    report rather than a mix of languages.
    """
    from tradingagents.dataflows.config import get_config

    lang = get_config().get("output_language", "English")
    if lang.strip().lower() == "english":
        return ""
    return f" Write your entire response in {lang}."


def _clean_identity_value(value: Any) -> str | None:
    """Return a trimmed string, or None for empty / placeholder-ish values."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.lower() in {"none", "n/a", "nan", "null"}:
        return None
    return cleaned


@functools.lru_cache(maxsize=256)
def resolve_instrument_identity(ticker: str) -> dict:
    """Resolve deterministic identity metadata (company name, sector, …) for a ticker.

    This exists to stop the pipeline from hallucinating a *different* company
    when a chart pattern suggests a different industry than the real one
    (#814): without a ground-truth name, the market analyst would pattern-match
    the price action to a narrative and invent an identity that then cascaded
    through every downstream agent.

    Best-effort by design: if yfinance is unavailable, rate-limited, or doesn't
    recognise the ticker, we return ``{}`` and the caller falls back to
    ticker-only context rather than failing before analysis starts. Cached so
    the lookup happens at most once per ticker per process.

    The symbol is normalized first (e.g. ``XAUUSD`` -> ``GC=F``) so identity
    resolves for the same instrument the price path actually fetches (#983).
    """
    from tradingagents.dataflows.symbol_utils import normalize_symbol

    try:
        info = yf.Ticker(normalize_symbol(ticker)).info or {}
    except Exception as exc:  # noqa: BLE001 — fail open, never block the run
        logger.debug("Could not resolve instrument identity for %s: %s", ticker, exc)
        return {}

    identity: dict[str, str] = {}
    company_name = _clean_identity_value(info.get("longName")) or _clean_identity_value(
        info.get("shortName")
    )
    if company_name:
        identity["company_name"] = company_name
    for source_key, target_key in (
        ("sector", "sector"),
        ("industry", "industry"),
        ("exchange", "exchange"),
        ("quoteType", "quote_type"),
    ):
        value = _clean_identity_value(info.get(source_key))
        if value:
            identity[target_key] = value
    return identity


def build_instrument_context(
    ticker: str,
    asset_type: str = "stock",
    identity: Mapping[str, str] | None = None,
) -> str:
    """Describe the exact instrument so agents preserve identity and ticker.

    When ``identity`` is provided (resolved deterministically via
    :func:`resolve_instrument_identity`), the company name and business
    classification are injected so agents anchor to the real company rather
    than pattern-matching the price chart to a wrong one (#814).
    """
    is_crypto = asset_type == "crypto"
    instrument_label = "asset" if is_crypto else "instrument"
    context = (
        f"The {instrument_label} to analyze is `{ticker}`. "
        "Use this exact ticker in every tool call, report, and recommendation, "
        "preserving any exchange suffix (e.g. `.TO`, `.L`, `.HK`, `.T`, `-USD`)."
    )

    details = []
    if identity:
        name = identity.get("company_name") or identity.get("name")
        if name:
            details.append(f"{'Name' if is_crypto else 'Company'}: {name}")
        sector, industry = identity.get("sector"), identity.get("industry")
        if sector and industry:
            details.append(f"Business classification: {sector} / {industry}")
        elif sector:
            details.append(f"Sector: {sector}")
        elif industry:
            details.append(f"Industry: {industry}")
        if identity.get("exchange"):
            details.append(f"Exchange: {identity['exchange']}")

    if details:
        context += (
            f" Resolved identity: {'; '.join(details)}. "
            "Do not substitute a different company or ticker unless a tool "
            "result explicitly disproves this resolved identity."
        )

    if is_crypto:
        context += (
            " Treat it as a crypto asset rather than a company, and do not "
            "assume company fundamentals are available."
        )
    return context


_MIN_REPORT_CHARS = 400


def _incomplete_reason(result) -> str | None:
    """Why a no-tool-call reply is not a usable final report, or None if it is."""
    if getattr(result, "invalid_tool_calls", None):
        return "the model emitted a malformed tool call"
    meta = getattr(result, "response_metadata", None) or {}
    if (meta.get("finish_reason") or meta.get("stop_reason")) in ("length", "max_tokens"):
        return "the model's output was cut off at its token limit"
    content = result.content if isinstance(result.content, str) else str(result.content or "")
    if len(content.strip()) < _MIN_REPORT_CHARS:
        return "the reply was too short to be a report"
    return None


def invoke_tool_analyst(chain, messages, retries: int = 1):
    """Invoke a tool-using analyst chain; return ``(result, report)``.

    A reply without tool calls used to be taken as the final report even when
    it was a truncated preamble (a ZS run's fundamentals section was the single
    line "Now the annual statements to reconcile ... acqui"). Now such a reply
    is retried; if it is still incomplete, the report is returned with a
    visible INCOMPLETE banner so downstream agents treat the section as
    missing instead of as evidence.
    """
    for _ in range(retries + 1):
        result = chain.invoke(messages)
        if result.tool_calls:
            return result, ""
        problem = _incomplete_reason(result)
        if problem is None:
            return result, result.content
    content = result.content if isinstance(result.content, str) else str(result.content or "")
    banner = (f"**[INCOMPLETE REPORT: {problem}. Treat this analyst's section as missing; "
              "do not cite it as evidence.]**")
    return result, f"{banner}\n\n{content}".rstrip()


def get_instrument_context_from_state(state: Mapping[str, Any], role=None) -> str:
    """Return the instrument context for the current run.

    Prefers the identity-resolved context computed once at run start and
    stored on the state (see ``TradingAgentsGraph.resolve_instrument_context``).
    Falls back to a ticker-only context — with no network lookup — when the
    state was constructed without it (bare programmatic states, tests), so a
    consumer is never forced to make a yfinance call mid-graph.

    Appends the run's fact sheet and approved research quality policies (if
    any) so every agent in the graph sees the same figures and standing rules
    without individual prompt edits.
    """
    context = state.get("instrument_context")
    if not (isinstance(context, str) and context.strip()):
        context = build_instrument_context(
            str(state["company_of_interest"]),
            state.get("asset_type", "stock"),
        )
    audit = state.get("audit", {})
    fact_sheet = state.get("fact_sheet")
    if role and audit:
        import json
        import re
        scope = {"market": ("Price",), "news": ("Latest earnings",), "social": ()}
        if role in scope:
            parts = re.split(r"(?m)^### ", fact_sheet or "")
            fact_sheet = "\n".join("### "+s for s in parts if s.startswith(scope[role]))
        f = audit.get("frame", {})
        if role == "fundamentals":
            fact_sheet = "\n".join("### "+s for s in re.split(r"(?m)^### ",fact_sheet or "")[1:]
                                  if not s.startswith("Price"))
        if role not in scope:
            relevant = {k:v for k,v in f.items() if k not in ("guidance","moves","quarters","pe_history")}
            context += "\nVerified inputs and valuation " + json.dumps(relevant, default=str)
        if role in ("news","research_manager","portfolio_manager","trader","critic"):
            context += "\nDated macro observations " + json.dumps(audit.get("macro", {}))
        if role in ("research_manager","trader"):
            for k in ("market_report","news_report","sentiment_report","fundamentals_report"):
                report = state.get(k, "")
                context += "\n"+k+"\n"+report[:650]+"\n"+"\n".join(
                    x for x in report.splitlines() if x.startswith("|"))[:850]
        context += f"\nHorizon {f.get('horizon_months')} months. {audit.get('mode')} mode. "
        if audit.get("mode") != "live":
            context += "Only use supplied dated data. No live lookups. Flag gaps."
        if role in ("research_manager","portfolio_manager"):
            from tradingagents.validation import ACTIONS
            context += ("\nFill all decision fields including actions, size as percent of normal, trigger, stop, "
                        "fundamental invalidation, horizon_months and confidence 1-5. Use this action mapping "
                        +json.dumps(ACTIONS)+". For bear, base and bull supply probabilities totaling 100 and "
                        "multiples on the selected basis. Use next_forward_eps for a 12-month forward EPS frame. "
                        "If unavailable leave scenarios empty. Explain assumption changes. Code calculates all prices. "
                        "Lead with the conclusion. Limit narrative to 400 words. In free text give a Rating: line.")
        if role in ("portfolio_manager","aggressive","neutral","conservative","trader"):
            context += "\nResearch assumptions " + json.dumps(state.get("research_data",{}))
        if role in ("bull","bear","aggressive","neutral","conservative"):
            context += "\nChallenge assumptions in 200 words. No transaction proposal. Explain changed inputs."
        if role == "trader":
            context += "\nLimit the trade rationale to 180 words."
        if role in ("market","news","social","fundamentals"):
            context += "\nLead with conclusions. Limit to 250 words. "+{
                "market":"Technicals only. No valuation or scenarios.",
                "news":"Dated events and macro only. No valuation or scenarios.",
                "social":"Sentiment and source quality only. No valuation or scenarios.",
                "fundamentals":"Financial analysis only. Propose scenario assumptions and cite inputs."
            }[role]
    if not role and audit:
        return context
    if isinstance(fact_sheet, str) and fact_sheet.strip():
        context = context.rstrip() + "\n\n" + fact_sheet
    policies = audit.get("policies", {}).get(role, state.get("research_policies"))
    if isinstance(policies, str) and policies.strip():
        context = context.rstrip() + "\n\n" + policies
    return context


def append_turn(history: str, speaker: str, content: Any) -> str:
    """Add one debate turn to a transcript, under its own heading.

    Each turn starts on a fresh line after a blank line, so markdown the
    speaker opens with (a heading, a table) renders as markdown and one turn
    cannot run into the next.
    """
    turn = f"### {speaker}\n\n{str(content).strip()}"
    return f"{history.rstrip()}\n\n{turn}" if history.strip() else turn


def create_msg_delete():
    def delete_messages(state):
        """Clear messages and add a context-anchored placeholder.

        The placeholder must not be a bare ``"Continue"``: some
        OpenAI-compatible providers interpret that literally as the user task
        and produce output about the word "continue" instead of analysing the
        instrument (#888). Anchoring it to the resolved instrument context and
        date keeps the next analyst on-task even if the provider treats the
        placeholder as a standalone request.
        """
        messages = state["messages"]
        removal_operations = [RemoveMessage(id=m.id) for m in messages]

        instrument_context = get_instrument_context_from_state(state)
        trade_date = state.get("trade_date", "the requested date")
        placeholder = HumanMessage(
            content=(
                f"Proceed with your assigned analysis for this workflow. "
                f"{instrument_context} The analysis date is {trade_date}."
            )
        )
        return {"messages": removal_operations + [placeholder]}

    return delete_messages
