"""Per-node statistics and isolated analyst execution for the trading graph."""

from collections import Counter, OrderedDict
from math import isfinite
from threading import Lock
from time import perf_counter, time

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.runnables.config import merge_configs
from langgraph.graph import END, START, StateGraph

from tradingagents.agents.utils.agent_states import AgentState
from tradingagents.dataflows.run_cache import RequestCache, request_scope


def _price(prices, model, usage):
    """No price is different from a free call. Never infer rates from a model tier."""
    rates = prices.get(model) if isinstance(prices, dict) else None
    if not isinstance(rates, dict):
        return None
    pair = (rates.get("input"), rates.get("output"))
    if not all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in pair):
        return None
    return (pair[0] * usage[0] + pair[1] * usage[1]) / 1_000_000


class RoleMeter(BaseCallbackHandler):
    """Collect observed calls only. No prompts, provider responses or keys are retained."""

    def __init__(self, role, prices):
        self.role = role
        self.prices = prices
        self._time = time()
        self._started = perf_counter()
        self._counts = Counter()
        self._calls = {}
        self._lock = Lock()

    def increment(self, key):
        with self._lock:
            self._counts[key] += 1

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        params = kwargs.get("invocation_params") or {}
        model = (kwargs.get("metadata") or {}).get("ls_model_name") or params.get("model_name") or params.get("model")
        with self._lock:
            self._calls[run_id] = {"model": str(model or "unknown"), "cost_usd": None}

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.on_llm_start(serialized, None, **kwargs)

    def on_llm_end(self, response, *, run_id, **kwargs):
        output = response.llm_output or {}
        usage = output.get("token_usage") or output.get("usage") or {}
        model = output.get("model_name") or output.get("model")
        if response.generations and response.generations[0]:
            message = getattr(response.generations[0][0], "message", None)
            metadata = getattr(message, "response_metadata", {}) or {}
            model = model or metadata.get("model_name") or metadata.get("model")
            if len(response.generations) == 1:
                usage = getattr(message, "usage_metadata", None) or usage
        counts = (usage.get("input_tokens", usage.get("prompt_tokens")),
                  usage.get("output_tokens", usage.get("completion_tokens")))
        with self._lock:
            call = self._calls.setdefault(run_id, {"model": "unknown", "cost_usd": None})
            if model:
                call["model"] = str(model)
            if all(type(n) is int and n >= 0 for n in counts):
                call.update(input_tokens=counts[0], output_tokens=counts[1],
                            cost_usd=_price(self.prices, call["model"], counts))

    def on_llm_error(self, error, **kwargs):
        self.increment("llm_errors")

    def on_retry(self, retry_state, **kwargs):
        self.increment("observed_retries")

    def on_tool_start(self, serialized, input_str, **kwargs):
        self.increment("tool_calls")

    def snapshot(self):
        with self._lock:
            calls = list(self._calls.values())
            counts = {key: self._counts[key] for key in (
                "tool_calls", "observed_retries", "llm_errors", "cache_hits",
                "vendor_calls", "vendor_fallbacks",
            )}
            return {
                "role": self.role, "started_at": self._time, "elapsed_s": round(perf_counter() - self._started, 6),
                "models": calls, "llm_calls": len(calls), **counts,
                **{key: sum(c[key] for c in calls) if calls and all(
                    c.get(key) is not None for c in calls) else None
                   for key in ("input_tokens", "output_tokens", "cost_usd")},
            }


class Execution:
    """Bounded process-local cache per graph, scoped by immutable run identity."""

    def __init__(self, config):
        self.config = config
        self._runs = OrderedDict()
        self._lock = Lock()

    def cache(self, state):
        if not state.get("run_id") or not self.config.get("cache_market_requests", True):
            return None
        key = (state["run_id"], state["company_of_interest"], state["trade_date"])
        with self._lock:
            if key not in self._runs:
                self._runs[key] = RequestCache()
            self._runs.move_to_end(key)
            if len(self._runs) > 4:
                self._runs.popitem(last=False)
            return self._runs[key]

    def measure(self, role, node):
        runnable = node if isinstance(node, Runnable) else RunnableLambda(node)

        def measured(state, config: RunnableConfig):
            meter = RoleMeter(role, self.config.get("model_prices") or {})
            child = merge_configs(config, {"callbacks": [meter]})
            with request_scope(state["trade_date"], self.cache(state), meter):
                update = runnable.invoke(state, config=child)
            return {**update, "execution_metrics": [meter.snapshot()]}

        return measured

    def isolated(self, spec, analyst, tools, router):
        """Each parent task has its own conversation and finite tool loop.

        The parent checkpointer can retain successful sibling writes on failure.
        The failing branch restarts from scratch on resume, so its own earlier
        provider calls may repeat.
        """
        limit = self.config.get("analyst_recursion_limit", 25)
        if type(limit) is not int or not 2 <= limit <= 100:
            raise ValueError("analyst_recursion_limit must be an integer from 2 to 100")
        graph = StateGraph(AgentState)
        graph.add_node(spec.agent_node, analyst)
        graph.add_node(spec.tool_node, tools)
        graph.add_edge(START, spec.agent_node)
        graph.add_edge(spec.tool_node, spec.agent_node)
        graph.add_conditional_edges(spec.agent_node, router, {
            spec.tool_node: spec.tool_node, spec.clear_node: END,
        })
        branch = graph.compile(checkpointer=False)

        def isolated_analyst(state, config: RunnableConfig):
            # Never forward another analyst's report, messages or accumulated counters.
            initial = {k: state[k] for k in (
                "company_of_interest", "asset_type", "trade_date", "instrument_context",
                "research_policies", "fact_sheet", "run_id",
            ) if k in state}
            initial["messages"] = [("human", state["company_of_interest"])]
            result = branch.invoke(initial, config={**config, "recursion_limit": limit})
            report = result.get(spec.report_key)
            if not isinstance(report, str) or not report.strip():
                raise ValueError(f"{spec.agent_node} returned no report")
            return {spec.report_key: report}

        return self.measure(spec.agent_node, isolated_analyst)
