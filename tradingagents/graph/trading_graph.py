# TradingAgents/graph/trading_graph.py

import functools
import hashlib
import json
import logging
import os
import uuid
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yfinance as yf
from langgraph.prebuilt import ToolNode

# Import the abstract tool methods from agent_utils
from tradingagents.agents.utils.agent_utils import (
    build_instrument_context,
    get_balance_sheet,
    get_cashflow,
    get_fundamentals,
    get_global_news,
    get_income_statement,
    get_indicators,
    get_insider_transactions,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
    get_stock_data,
    get_verified_market_snapshot,
    resolve_instrument_identity,
)
from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.dataflows.config import reset_config
from tradingagents.dataflows.fact_sheet import build_fact_sheet
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.llm_clients import create_llm_client
from tradingagents.policy_store import policy_tags_for_identity, select_approved_policies
from tradingagents.reporting import write_report_tree

from .checkpointer import clear_checkpoint, get_checkpointer, thread_id
from .conditional_logic import ConditionalLogic
from .propagation import Propagator
from .reflection import Reflector
from .setup import GraphSetup
from .signal_processing import SignalProcessor

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def _code_version() -> str:
    """Short git commit of this checkout, "+changes" when the tree is edited;
    the package version when git is unavailable."""
    import subprocess

    repo = Path(__file__).resolve().parents[2]
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, timeout=5,
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                               cwd=repo, timeout=5, capture_output=True, text=True).stdout.strip()
        return sha + ("+changes" if dirty else "")
    except Exception:  # noqa: BLE001 — not a git checkout (installed package)
        try:
            from importlib.metadata import version

            return "tradingagents " + version("tradingagents")
        except Exception:  # noqa: BLE001
            return "unknown"


def _coerce_max_retries(value):
    """Validate an ``llm_max_retries`` value to a non-negative int.

    Accepts an int or a numeric string (env vars arrive as strings). Rejects
    booleans and negatives loudly so a misconfiguration fails at startup rather
    than silently disabling retries.
    """
    if isinstance(value, bool):
        raise ValueError(f"llm_max_retries must be an integer, not a boolean: {value!r}")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"llm_max_retries must be an integer, got {value!r}") from exc
    if n < 0:
        raise ValueError(f"llm_max_retries must be >= 0, got {n}")
    return n


def _clean(obj, redact):
    if isinstance(obj, dict):
        return {k: _clean(v, redact) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v, redact) for v in obj]
    return redact(obj) if isinstance(obj, str) else obj


class TradingAgentsGraph:
    """Main class that orchestrates the trading agents framework."""

    def __init__(
        self,
        selected_analysts=("market", "social", "news", "fundamentals"),
        debug=False,
        config: dict[str, Any] = None,
        callbacks: list | None = None,
    ):
        """Initialize the trading agents graph and components.

        Args:
            selected_analysts: List of analyst types to include
            debug: Whether to run in debug mode
            config: Configuration dictionary. If None, uses default config
            callbacks: Optional list of callback handlers (e.g., for tracking LLM/tool stats)
        """
        self.debug = debug
        self.config = deepcopy(config or DEFAULT_CONFIG)
        self.callbacks = callbacks or []

        # Update the interface's config
        reset_config(self.config)

        # Create necessary directories
        os.makedirs(self.config["data_cache_dir"], exist_ok=True)
        os.makedirs(self.config["results_dir"], exist_ok=True)

        # Initialize LLMs with provider-specific thinking configuration
        llm_kwargs = self._get_provider_kwargs()

        if self.config.get("local_only"):
            llm_kwargs["local_only"] = True
        # Add callbacks to kwargs if provided (passed to LLM constructor)
        if self.callbacks:
            llm_kwargs["callbacks"] = self.callbacks

        deep_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["deep_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )
        quick_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["quick_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )

        self.deep_thinking_llm = deep_client.get_llm()
        self.quick_thinking_llm = quick_client.get_llm()

        # Build per-role LLMs from agent_llms config, falling back to global quick/deep
        default_quick = {
            "provider": self.config["llm_provider"],
            "model": self.config["quick_think_llm"],
            "base_url": self.config.get("backend_url"),
        }
        default_deep = {
            "provider": self.config["llm_provider"],
            "model": self.config["deep_think_llm"],
            "base_url": self.config.get("backend_url"),
        }
        agent_llms_cfg = self.config.get("agent_llms") or {}
        # Kept so each run can record which model played which role.
        self.role_llm_configs = {
            "analysts": agent_llms_cfg.get("analysts", default_quick),
            "bull_researcher": agent_llms_cfg.get("bull_researcher", default_quick),
            "bear_researcher": agent_llms_cfg.get("bear_researcher", default_quick),
            "research_manager": agent_llms_cfg.get("research_manager", default_deep),
            "trader": agent_llms_cfg.get("trader", default_quick),
            "debators": agent_llms_cfg.get("debators", default_quick),
            "portfolio_manager": agent_llms_cfg.get("portfolio_manager", default_deep),
            # Falls back to the PM's model when unset, matching prior behaviour.
            "report_critic": agent_llms_cfg.get(
                "report_critic", agent_llms_cfg.get("portfolio_manager", default_deep)
            ),
        }
        role_llms = {role: self._build_role_llm(cfg) for role, cfg in self.role_llm_configs.items()}

        self.memory_log = TradingMemoryLog(self.config)

        # Create tool nodes
        self.tool_nodes = self._create_tool_nodes()

        # Initialize components
        self.conditional_logic = ConditionalLogic(
            max_debate_rounds=self.config["max_debate_rounds"],
            max_risk_discuss_rounds=self.config["max_risk_discuss_rounds"],
        )
        self.graph_setup = GraphSetup(
            role_llms,
            self.tool_nodes,
            self.conditional_logic,
            config=self.config,
        )

        self.propagator = Propagator(
            max_recur_limit=self.config.get("max_recur_limit", 100),
        )
        self.reflector = Reflector(self.quick_thinking_llm)
        self.signal_processor = SignalProcessor(self.quick_thinking_llm)

        # State tracking
        self.curr_state = None
        self.ticker = None
        self.log_states_dict = {}  # date to full state dict

        # Graph-shape-affecting run choices, kept for the checkpoint signature.
        self.selected_analysts = tuple(selected_analysts)

        # Set up the graph: keep the workflow for recompilation with a checkpointer.
        self.workflow = self.graph_setup.setup_graph(selected_analysts)
        self.graph = self.workflow.compile()
        self._checkpointer_ctx = None

    def _get_provider_kwargs(self) -> dict[str, Any]:
        """Get provider-specific kwargs for LLM client creation."""
        kwargs = {}
        provider = self.config.get("llm_provider", "").lower()

        if provider == "google":
            thinking_level = self.config.get("google_thinking_level")
            if thinking_level:
                kwargs["thinking_level"] = thinking_level

        elif provider == "openai":
            reasoning_effort = self.config.get("openai_reasoning_effort")
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort

        elif provider == "anthropic":
            effort = self.config.get("anthropic_effort")
            if effort:
                kwargs["effort"] = effort

        # Sampling temperature is cross-provider: forward it whenever set.
        # float() here so a value coming from a TRADINGAGENTS_TEMPERATURE env
        # string ("0.2") works the same as a programmatic float.
        temperature = self.config.get("temperature")
        if temperature is not None and temperature != "":
            kwargs["temperature"] = float(temperature)

        # SDK retry budget is cross-provider. Forward it only when explicitly set
        # so each provider keeps its own default (usually 2) otherwise (#1091).
        max_retries = self.config.get("llm_max_retries")
        if max_retries is not None and max_retries != "":
            kwargs["max_retries"] = _coerce_max_retries(max_retries)

        timeout = self.config.get("llm_timeout")
        if timeout is not None and timeout != "":
            kwargs["timeout"] = float(timeout)

        return kwargs

    def _build_role_llm(self, role_cfg: dict) -> Any:
        """Create an LLM instance for a specific role config dict."""
        provider = role_cfg["provider"]
        kwargs: dict[str, Any] = {}

        # Per-role effort overrides the global setting for this provider.
        role_effort = role_cfg.get("reasoning_effort") or None
        if provider == "google":
            effort = role_effort or self.config.get("google_thinking_level")
            if effort:
                kwargs["thinking_level"] = effort
        elif provider == "openai":
            effort = role_effort or self.config.get("openai_reasoning_effort")
            if effort:
                kwargs["reasoning_effort"] = effort
        elif provider == "anthropic":
            effort = role_effort or self.config.get("anthropic_effort")
            if effort:
                kwargs["effort"] = effort

        temperature = self.config.get("temperature")
        if temperature is not None and temperature != "":
            kwargs["temperature"] = float(temperature)

        max_retries = self.config.get("llm_max_retries")
        if max_retries is not None and max_retries != "":
            kwargs["max_retries"] = _coerce_max_retries(max_retries)

        timeout = self.config.get("llm_timeout")
        if timeout is not None and timeout != "":
            kwargs["timeout"] = float(timeout)

        if self.callbacks:
            kwargs["callbacks"] = self.callbacks

        if self.config.get("local_only"):
            kwargs["local_only"] = True
        client = create_llm_client(
            provider=provider,
            model=role_cfg["model"],
            base_url=role_cfg.get("base_url"),
            **kwargs,
        )
        return client.get_llm()

    def _create_tool_nodes(self) -> dict[str, ToolNode]:
        """Create tool nodes for different data sources using abstract methods."""
        return {
            "market": ToolNode(
                [
                    # Core stock data tools
                    get_stock_data,
                    # Technical indicators
                    get_indicators,
                    # Deterministic verification snapshot (bound to the analyst
                    # LLM and required by its prompt; must be executable here or
                    # the call fails and the model reports it "unavailable").
                    get_verified_market_snapshot,
                ]
            ),
            "social": ToolNode(
                [
                    # News tools for social media analysis
                    get_news,
                ]
            ),
            "news": ToolNode(
                [
                    # News and insider information
                    get_news,
                    get_global_news,
                    get_insider_transactions,
                    get_macro_indicators,
                    get_prediction_markets,
                ]
            ),
            "fundamentals": ToolNode(
                [
                    # Fundamental analysis tools
                    get_fundamentals,
                    get_balance_sheet,
                    get_cashflow,
                    get_income_statement,
                ]
            ),
        }

    def _resolve_benchmark(self, ticker: str) -> str:
        """Pick the benchmark ticker for alpha calculation against ``ticker``.

        ``config["benchmark_ticker"]`` overrides everything when set; otherwise
        the suffix map matches the ticker's exchange suffix (e.g. ``.T`` for
        Tokyo). US-listed tickers without a dotted suffix fall through to the
        empty-suffix entry (SPY by default). Unrecognised suffixes (including
        US tickers with dots like ``BRK.B``) also fall back to the empty-suffix
        entry, which is the right default because the alpha calculation works
        in USD.
        """
        explicit = self.config.get("benchmark_ticker")
        if explicit:
            return explicit
        benchmark_map = self.config.get("benchmark_map", {})
        ticker_upper = ticker.upper()
        for suffix, benchmark in benchmark_map.items():
            if suffix and ticker_upper.endswith(suffix.upper()):
                return benchmark
        return benchmark_map.get("", "SPY")

    def _fetch_returns(
        self,
        ticker: str,
        trade_date: str,
        holding_days: int = 21,
        benchmark: str = "SPY",
    ) -> tuple[float | None, float | None, int | None]:
        """Fetch raw and alpha return for ticker over holding_days from trade_date.

        ``holding_days`` counts trading days; 21 is about a calendar month, the
        same first horizon the web case files score. An outcome is returned only
        once the full period has traded: a lesson drawn from two or three days
        of prices would teach the agents noise.

        ``benchmark`` is the index used as the alpha baseline (resolved by the
        caller via ``_resolve_benchmark``). Returns ``(raw_return, alpha_return,
        actual_holding_days)`` or ``(None, None, None)`` if price data is
        unavailable (too recent, delisted, or network error).
        """
        from tradingagents.dataflows.symbol_utils import normalize_symbol

        try:
            start = datetime.strptime(trade_date, "%Y-%m-%d")
            # Calendar days enough to cover the trading days plus weekends/holidays.
            end = start + timedelta(days=int(holding_days * 7 / 5) + 10)
            end_str = end.strftime("%Y-%m-%d")

            # Normalize so the realized-return lookup hits the same instrument
            # the analysis priced (e.g. XAUUSD -> GC=F) (#984). The benchmark is
            # already a canonical Yahoo symbol from ``_resolve_benchmark``.
            stock = yf.Ticker(normalize_symbol(ticker)).history(start=trade_date, end=end_str)
            bench = yf.Ticker(benchmark).history(start=trade_date, end=end_str)

            if len(stock) <= holding_days or len(bench) <= holding_days:
                return None, None, None  # period not over yet — try again next run

            actual_days = holding_days
            raw = float(
                (stock["Close"].iloc[actual_days] - stock["Close"].iloc[0]) / stock["Close"].iloc[0]
            )
            bench_ret = float(
                (bench["Close"].iloc[actual_days] - bench["Close"].iloc[0]) / bench["Close"].iloc[0]
            )
            alpha = raw - bench_ret
            return raw, alpha, actual_days
        except Exception as e:
            logger.warning(
                "Could not resolve outcome for %s on %s vs %s (will retry next run): %s",
                ticker,
                trade_date,
                benchmark,
                e,
            )
            return None, None, None

    def _resolve_pending_entries(self, ticker: str) -> None:
        """Resolve pending log entries for ticker at the start of a new run.

        Fetches returns for each same-ticker pending entry, generates reflections,
        then writes all updates in a single atomic batch write to avoid redundant I/O.
        Skips entries whose price data is not yet available (too recent or delisted).

        Trade-off: only same-ticker entries are resolved per run.  Entries for
        other tickers accumulate until that ticker is run again.
        """
        pending = [e for e in self.memory_log.get_pending_entries() if e["ticker"] == ticker]
        if not pending:
            return

        benchmark = self._resolve_benchmark(ticker)
        updates = []
        for entry in pending:
            raw, alpha, days = self._fetch_returns(
                ticker,
                entry["date"],
                benchmark=benchmark,
            )
            if raw is None:
                continue  # price not available yet — try again next run
            reflection = self.reflector.reflect_on_final_decision(
                final_decision=entry.get("decision", ""),
                raw_return=raw,
                alpha_return=alpha,
                benchmark_name=benchmark,
            )
            updates.append(
                {
                    "ticker": ticker,
                    "trade_date": entry["date"],
                    "raw_return": raw,
                    "alpha_return": alpha,
                    "holding_days": days,
                    "reflection": reflection,
                }
            )

        if updates:
            self.memory_log.batch_update_with_outcomes(updates)

    def resolve_instrument_context(self, ticker: str, asset_type: str = "stock") -> str:
        """Resolve ticker identity once and return the full instrument context.

        Deterministic yfinance lookup (cached, fail-open) injected into a
        context string so every agent anchors to the real company instead of
        hallucinating one from the price chart (#814). Both the propagate()
        path and the CLI call this so the resolved identity reaches the whole
        graph regardless of entry point.
        """
        identity = resolve_instrument_identity(ticker)
        return build_instrument_context(ticker, asset_type, identity)

    def build_initial_state(self, ticker: str, trade_date, asset_type: str = "stock") -> dict:
        """Build the graph's initial state with identity, past context and policies.

        The single entry point for every caller (propagate, CLI, web UI) so no
        path silently drops the resolved identity, the memory-log context, the
        sector-scoped approved policies, or the shared fact sheet.
        """
        from datetime import date

        from tradingagents.policy_store import PolicySelection

        live = str(trade_date) == date.today().isoformat()
        identity = resolve_instrument_identity(ticker) if live else {}
        policy_tags = policy_tags_for_identity(identity, asset_type)
        self.last_policy_selection = (select_approved_policies(applies_to=policy_tags)
                                      if live else PolicySelection())
        facts = {}
        state = self.propagator.create_initial_state(
            ticker,
            trade_date,
            asset_type=asset_type,
            past_context=self.memory_log.get_past_context(ticker, before=str(trade_date)),
            instrument_context=build_instrument_context(ticker, asset_type, identity),
            research_policies=self.last_policy_selection.text,
            fact_sheet=build_fact_sheet(ticker, str(trade_date), asset_type, facts=facts),
        )

        state.update(facts=facts, selected_analysts=list(self.selected_analysts),
                     run_id=self.config.get("run_id") or uuid.uuid4().hex, run_stamp=self.run_stamp())
        return state

    def _run_signature(self, asset_type: str) -> str:
        """Graph-shape inputs that must invalidate a checkpoint if changed.

        Keyed into the checkpoint thread ID so a resume under a different analyst
        selection, debate/risk depth, or asset mode starts fresh instead of
        silently continuing the previous graph (#1089).
        """
        options = {k: v for k, v in self.config.items() if k != "run_id"}
        payload = [asset_type, self.selected_analysts, options, _code_version()]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()

    def propagate(self, company_name, trade_date, asset_type: str = "stock"):
        """Run the trading agents graph for a company on a specific date.

        ``asset_type`` selects between the stock pipeline (default) and the
        crypto pipeline (``"crypto"``) shipped in #567 — the CLI auto-detects
        from the ticker; programmatic callers pass it explicitly. When
        ``checkpoint_enabled`` is set in config, the graph is recompiled with
        a per-ticker SqliteSaver so a crashed run can resume from the last
        successful node on a subsequent invocation with the same ticker+date.
        """
        init_agent_state = self.prepare_run(company_name, trade_date, asset_type)

        try:
            result = self._run_graph(company_name, trade_date, init_agent_state, asset_type=asset_type)
        finally:
            self.finish_stream()
        self.refresh_outcomes()
        return result

    def save_reports(self, final_state, ticker, save_path=None) -> Path:
        """Write the markdown report tree for a completed run, like the CLI does.

        Programmatic callers get the same on-disk reports the CLI produces. Pass
        an explicit ``save_path`` or let it default under ``results_dir``.
        """
        if save_path is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            save_path = (
                Path(self.config["results_dir"])
                / "reports"
                / f"{safe_ticker_component(ticker)}_{stamp}"
            )
        return write_report_tree(final_state, ticker, save_path)

    def prepare_run(self, company_name, trade_date, asset_type: str = "stock") -> dict:
        """Restore a frozen snapshot before doing any provider work."""
        from datetime import date

        safe_ticker_component(company_name)
        if date.fromisoformat(str(trade_date)).isoformat() != str(trade_date):
            raise ValueError("Expected YYYY-MM-DD")
        self.ticker = company_name
        reset_config(self.config)
        if self.config.get("checkpoint_enabled"):
            tid = thread_id(company_name, str(trade_date), self._run_signature(asset_type))
            with get_checkpointer(self.config["data_cache_dir"], company_name) as saver:
                snapshot = self.workflow.compile(checkpointer=saver).get_state(
                    {"configurable": {"thread_id": tid}})
                if snapshot.values and snapshot.values.get("run_id"):
                    return dict(snapshot.values)
        return self.build_initial_state(company_name, trade_date, asset_type)

    def prepare_stream(self, init, args):
        if not self.config.get("checkpoint_enabled"):
            return init, args
        signature = self._run_signature(init.get("asset_type", "stock"))
        tid = thread_id(self.ticker, str(init["trade_date"]), signature)
        cfg = args.setdefault("config", {})
        cfg.setdefault("configurable", {})["thread_id"] = tid
        ctx = get_checkpointer(self.config["data_cache_dir"], self.ticker)
        saver = ctx.__enter__()
        self._checkpointer_ctx = ctx
        try:
            self.graph = self.workflow.compile(checkpointer=saver)
            saved = self.graph.get_state(cfg)
            if saved.values and saved.values.get("run_id"):
                if init["run_id"] != saved.values["run_id"]:
                    raise RuntimeError("Checkpoint changed during launch")
                return None, args
            return init, args
        except BaseException:
            self.finish_stream()
            raise

    def finish_stream(self):
        if self._checkpointer_ctx is not None:
            ctx, self._checkpointer_ctx = self._checkpointer_ctx, None
            ctx.__exit__(None, None, None)
            self.graph = self.workflow.compile()

    def refresh_outcomes(self):
        """Outcome retrieval is separate from generating a recommendation."""
        from tradingagents.evaluator import record_due_outcomes, sync_memory

        try:
            record_due_outcomes()
            sync_memory(self.memory_log)
        except Exception as exc:
            logger.warning("Outcome refresh deferred (%s)", type(exc).__name__)

    def record_run(self, company_name, trade_date, final_state: dict) -> None:
        """Persist evidence before downstream processing. Retain failures for retry."""
        from tradingagents.integrity import review
        from tradingagents.validation import assess

        self.curr_state = final_state
        final_state.setdefault("run_id", uuid.uuid4().hex)
        try:
            valuation = assess(final_state, self.config)
        except Exception as exc:
            valuation = {"blocked": True, "reasons": [f"Valuation failed ({type(exc).__name__})"]}
        record = review(final_state, valuation)
        final_state["run_record"] = record
        if company_name != final_state.get("company_of_interest") or str(trade_date) != final_state.get("trade_date"):
            record.update(eligibility="blocked", do_not_trade=True, restricted=True, entry_status="blocked")
            record["error"] = "Run identity mismatch"
            record["reasons"].append(record["error"])
            return
        reserved = False
        try:
            self._reserve_run(final_state)
            reserved = True
            if final_state.get("run_error"):
                record["error"] = "Run interrupted"
            self._log_state(trade_date, final_state)
            if final_state.get("run_error"):
                return
            self._evaluate(final_state)
            self._log_state(trade_date, final_state)
            if self.config.get("checkpoint_enabled"):
                clear_checkpoint(self.config["data_cache_dir"], company_name, str(trade_date),
                                 self._run_signature(final_state.get("asset_type", "stock")))
        except Exception as exc:
            message = f"Run persistence failed ({type(exc).__name__})"
            record["error"] = message
            record["reasons"].append(message)
            if record["eligibility"] == "eligible":
                record.update(eligibility="review", entry_status="insufficient")
            logger.error("%s", message)
            if reserved:
                try:
                    self._log_state(trade_date, final_state)
                except Exception:
                    logger.error("Could not save failure status")

    def _reserve_run(self, state):
        """Reserve the ID across tickers before updating either report file."""
        import re

        from tradingagents.privacy import redact

        run_id = state["run_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
            raise ValueError("Invalid run ID")
        folder = Path(self.config["results_dir"]) / ".run-ids"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{run_id}.sha256"
        fields = ("company_of_interest", "trade_date", "asset_type", "decision_data",
                  "facts", "final_trade_decision", "analyst_review", "research_policies",
                  "instrument_context", "fact_sheet", "selected_analysts", "market_report",
                  "sentiment_report", "news_report", "fundamentals_report", "investment_plan",
                  "trader_investment_plan", "investment_debate_state", "risk_debate_state")
        evidence = _clean({k: state.get(k) for k in fields}, redact)
        digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, allow_nan=False).encode()).hexdigest()
        try:
            with path.open("x", encoding="utf-8") as out:
                out.write(digest)
        except FileExistsError:
            if path.read_text(encoding="utf-8") != digest:
                raise ValueError("Run ID already reserved for different evidence") from None

    def _evaluate(self, state):
        from tradingagents.agents.utils.rating import parse_rating
        from tradingagents.evaluator import evaluate_run
        from tradingagents.outcomes import benchmark_for, sector_for

        r = state["run_record"]
        pm = state.get("decision_data") or {}
        facts = state.get("facts") or {}
        valuation = r["valuation"]
        ticker, day = state["company_of_interest"], state["trade_date"]
        stamp = state.get("run_stamp") or self.run_stamp()
        bench = benchmark_for(ticker, self.config)
        decision = state.get("final_trade_decision", "")
        context = dict(r, facts=facts, sector=facts.get("sector"), decision_data=pm,
                       model=stamp["models"].get("portfolio_manager"), method=valuation.get("method"),
                       confidence=r["evidence_confidence"]["level"], benchmark=bench,
                       sector_benchmark=sector_for(facts.get("sector"), bench),
                       industry=facts.get("industry"), cost_bps=self.config.get("cost_bps"), target=valuation.get("weighted_value"),
                       stop=pm.get("stop_loss"), entry_trigger=pm.get("entry_trigger"),
                       fill_convention=self.config.get("fill_convention"),
                       level_basis=self.config.get("level_basis"),
                       baseline_ratings={"financial_screen": valuation["suggested_rating"]}
                       if valuation.get("suggested_rating") else {},
                       entry_price=pm.get("entry_price"), mode=self.config.get("research_mode", "full"),
                       agent_ratings={k: parse_rating(state[k]) for k in r["sections"]
                                      if state.get(k) and k != "final_trade_decision"})
        from tradingagents.privacy import redact

        decision = redact(decision)
        context = _clean(context, redact)
        result = evaluate_run(r["run_id"], ticker, day, redact(state.get("analyst_review", "")),
                              decision, rating=r["rating"], run=_clean(stamp, redact), context=context)
        r["new_rules"] = result.get("candidates_written", 0)
        if r["eligibility"] == "eligible" and not result["case"]["eligible"]:
            r.update(eligibility="review", entry_status="insufficient")
            r["reasons"].append("Outcome ledger could not verify eligibility")
        if result.get("primary") and r["eligibility"] == "eligible":
            self.memory_log.store_decision(ticker=ticker, trade_date=day, final_trade_decision=decision,
                                           rating=r["rating"])

    def run_stamp(self) -> dict:
        """What produced this run: code version, model per role, temperature and
        the approved rules given to the agents (and any left out)."""
        selection = getattr(self, "last_policy_selection", None)
        return {
            "code_version": _code_version(),
            "parallel_analysts": bool(self.config.get("parallel_analysts")),
            "debate_opener": self.config.get("debate_opener", "bull"),
            "max_debate_rounds": self.config.get("max_debate_rounds"),
            "models": {role: f"{cfg.get('provider')}:{cfg.get('model')}"
                       for role, cfg in self.role_llm_configs.items()},
            "temperature": self.config.get("temperature"),
            "rules_used": list(getattr(selection, "used", [])),
            "rules_dropped": list(getattr(selection, "dropped", [])),
            "rules_unreadable": list(getattr(selection, "unreadable", [])),
        }

    def _run_graph(self, company_name, trade_date, init_agent_state: dict,
                   asset_type: str = "stock"):
        """Execute the graph and write the resulting state to disk and memory log."""
        args = self.propagator.get_graph_args()

        init_agent_state, args = self.prepare_stream(init_agent_state, args)

        if self.debug:
            trace = []
            last_printed = None
            for chunk in self.graph.stream(init_agent_state, **args):
                if chunk.get("messages"):
                    msg = chunk["messages"][-1]
                    # Nodes after the trader don't append to messages, so the
                    # same trailing message repeats across chunks. Print it only
                    # when it changes (#1027); the trace/state merge is unchanged.
                    signature = (type(msg).__name__, getattr(msg, "content", None))
                    if signature != last_printed:
                        msg.pretty_print()
                        last_printed = signature
                trace.append(chunk)
            # Streamed chunks are per-node deltas. Merge them so the returned
            # state matches what graph.invoke() yields in the non-debug path.
            final_state = {}
            for chunk in trace:
                final_state.update(chunk)
        else:
            final_state = self.graph.invoke(init_agent_state, **args)

        self.record_run(company_name, trade_date, final_state)

        record = final_state["run_record"]
        return final_state, record["rating"] if record["eligibility"] == "eligible" else "Unknown"

    def _log_state(self, trade_date, final_state):
        """Log the final state to a JSON file."""
        self.log_states_dict[str(trade_date)] = {
            **{key: value for key, value in final_state.items() if key not in ("messages", "past_context")},
            "trader_investment_decision": final_state.get("trader_investment_plan", ""),
            "run": final_state.get("run_stamp") or self.run_stamp(),
        }

        # Save to file. Reject ticker values that would escape the
        # results directory when joined as a path component.
        safe_ticker = safe_ticker_component(self.ticker)
        directory = Path(self.config["results_dir"]) / safe_ticker / "TradingAgentsStrategy_logs"
        directory.mkdir(parents=True, exist_ok=True)

        from tradingagents.dataflows.utils import safe_ticker_component as safe
        from tradingagents.privacy import redact

        day = safe(str(trade_date))
        run_id = safe(str(final_state.get("run_id") or "legacy"), max_len=128)
        payload = self.log_states_dict[str(trade_date)]
        for name in (f"run_{run_id}.json", f"full_states_log_{day}.json"):
            tmp = directory / f".{uuid.uuid4().hex}.tmp"
            try:
                with tmp.open("x", encoding="utf-8") as f:
                    json.dump(_clean(payload, redact), f, indent=2, allow_nan=False)
                tmp.replace(directory / name)
            finally:
                tmp.unlink(missing_ok=True)

    def process_signal(self, full_signal):
        """Process a signal to extract the core decision."""
        return self.signal_processor.process_signal(full_signal)
