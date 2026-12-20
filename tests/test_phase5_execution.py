"""Offline integration tests using LangGraph, real ToolNode and deterministic agents."""

import unittest
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import GraphRecursionError
from langgraph.prebuilt import ToolNode

from tradingagents.dataflows import interface
from tradingagents.dataflows.run_cache import RequestCache, request_scope
from tradingagents.graph import setup
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.execution import Execution, RoleMeter
from tradingagents.graph.propagation import Propagator


def initial():
    state = Propagator().create_initial_state("TEST", "2024-03-04", instrument_context="Test Corp")
    return {**state, "run_id": "run", "execution_metrics": [{"role": "prior"}]}


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.calls = Counter()
        self.turns = []
        self.market_saved = Event()
        self.fail = False
        self.loop = False
        self.empty = False
        self.barrier = None

    def build(self, parallel=True, opener="bull", rounds=1, checkpointer=None, limit=12):
        @tool
        def quote():
            """Synthetic bounded market lookup."""
            return interface.route_to_vendor("get_stock_data", "TEST", "2024-01-01", "2024-03-04")

        def provider(*args):
            self.calls["provider"] += 1
            return "bounded result"

        for patcher in (patch.dict(interface.VENDOR_METHODS, {"get_stock_data": {"yfinance": provider}}),
                        patch.object(interface, "get_vendor", return_value="yfinance")):
            patcher.start()
            self.addCleanup(patcher.stop)

        def analyst(key):
            def run(state):
                self.calls[key] += 1
                if not isinstance(state["messages"][-1], ToolMessage) or self.loop:
                    if parallel and not self.loop:
                        self.assertEqual([m.content for m in state["messages"]], ["TEST"])
                        self.assertFalse(state.get("market_report"))
                    if self.barrier:
                        self.barrier.wait(timeout=5)
                    msg = AIMessage(content="", tool_calls=[{"name": "quote", "args": {}, "id": key}])
                    return {"messages": [msg]}
                self.assertEqual(state["messages"][-1].tool_call_id, key)
                self.assertEqual(state["messages"][-1].content, "bounded result")
                if self.fail and key == "news":
                    # A sibling that is still running at cancellation is not a completed task.
                    self.assertTrue(self.market_saved.wait(timeout=10), "market checkpoint missing")
                    raise RuntimeError("branch failed")
                return {"messages": [AIMessage(content=key)], key + "_report": "" if self.empty else key}
            return lambda llm: run

        def debate(role):
            def run(state):
                self.assertEqual((state["market_report"], state["news_report"]), ("market", "news"))
                self.turns.append(role)
                return {"investment_debate_state": {
                    "count": state["investment_debate_state"]["count"] + 1,
                    "current_response": role,
                }}
            return lambda llm: run

        def risk(role):
            def run(state):
                self.turns.append(role)
                return {"risk_debate_state": {
                    "count": state["risk_debate_state"]["count"] + 1, "latest_speaker": role,
                }}
            return lambda llm: run

        def step(name):
            def run(state):
                self.turns.append(name)
                return {"sender": name}
            return lambda llm: run

        with patch.multiple(
            setup, create_market_analyst=analyst("market"), create_news_analyst=analyst("news"),
            create_bull_researcher=debate("Bull"), create_bear_researcher=debate("Bear"),
            create_research_manager=step("Manager"), create_trader=step("Trader"),
            create_aggressive_debator=risk("Aggressive"), create_conservative_debator=risk("Conservative"),
            create_neutral_debator=risk("Neutral"), create_portfolio_manager=step("PM"),
            create_report_critic=step("Critic"),
        ):
            graph = setup.GraphSetup(
                defaultdict(object), {k: ToolNode([quote]) for k in ("market", "news")},
                ConditionalLogic(max_debate_rounds=rounds),
                {"parallel_analysts": parallel, "debate_opener": opener, "analyst_recursion_limit": limit},
            )
            return graph.setup_graph(["market", "news"]).compile(checkpointer=checkpointer)

    def test_parallel_isolated_join_cache_metrics_and_opener(self):
        self.barrier = Barrier(2)
        result = self.build(opener="bear", rounds=2).invoke(initial())
        self.assertEqual(self.turns, ["Bear", "Bull"] * 2 + [
            "Manager", "Trader", "Aggressive", "Conservative", "Neutral", "PM", "Critic"])
        self.assertEqual([m.content for m in result["messages"]], ["TEST"])
        self.assertEqual(self.calls, Counter(market=2, news=2, provider=1))
        metrics = result["execution_metrics"]
        self.assertEqual(len(metrics), len(self.turns) + 3)
        self.assertEqual(sum(m.get("cache_hits", 0) for m in metrics), 1)
        self.assertEqual(sum(m.get("tool_calls", 0) for m in metrics), 2)

    def test_serial_defaults_and_fresh_run(self):
        graph = self.build(parallel=False)
        graph.invoke(initial())
        self.assertEqual(self.turns[:2], ["Bull", "Bear"])
        self.assertEqual(self.calls["provider"], 1)
        graph.invoke({**initial(), "run_id": "fresh"})
        self.assertEqual(self.calls["provider"], 2)

    def test_failure_resume_does_not_repeat_successful_branch(self):
        self.fail = True
        self.barrier = Barrier(2)
        market_saved = self.market_saved

        class ObservedSaver(MemorySaver):
            def put_writes(self, config, writes, task_id, task_path=""):
                writes = list(writes)
                super().put_writes(config, writes, task_id, task_path)
                if any(channel == "market_report" and value for channel, value in writes):
                    market_saved.set()

        graph = self.build(checkpointer=ObservedSaver())
        config = {"configurable": {"thread_id": "failure"}}
        with self.assertRaisesRegex(RuntimeError, "branch failed"):
            graph.invoke(initial(), config=config)
        self.assertFalse(self.turns)
        self.fail = False
        self.barrier = None
        graph.invoke(None, config=config)
        self.assertEqual(self.calls["market"], 2)
        self.assertEqual(self.calls["news"], 4)
        self.assertEqual(self.turns.count("PM"), 1)

    def test_empty_branch_and_recursion_limit_stop_before_debate(self):
        self.empty = True
        with self.assertRaisesRegex(ValueError, "no report"):
            self.build().invoke(initial())
        self.loop = True
        with self.assertRaises(GraphRecursionError):
            self.build(limit=3).invoke(initial())
        self.assertFalse(self.turns)

    def test_reject_bad_selections_before_building_agents(self):
        for invalid in ([], ["bad"], ["market", "market"]):
            with self.assertRaises(ValueError):
                setup.GraphSetup({}, {}, ConditionalLogic()).setup_graph(invalid)


class MeterTests(unittest.TestCase):
    def test_real_callbacks_and_unpriced_model(self):
        model = FakeMessagesListChatModel(responses=[AIMessage(
            content="private", response_metadata={"model_name": "sample"},
            usage_metadata={"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
        )])

        def invoke(state):
            return {"market_report": model.invoke("test").content}

        for rates, cost in (({}, None), ({"sample": {"input": 2, "output": 5}}, 0.00004)):
            result = Execution({"model_prices": rates}).measure("Market", invoke)(initial(), {})
            row = result["execution_metrics"][0]
            self.assertEqual(row["llm_calls"], 1)
            self.assertEqual(row["input_tokens"], 10)
            self.assertEqual(row["cost_usd"], cost)
            self.assertNotIn("private", repr(row))

    def test_date_limit_including_tools_without_date_parameter(self):
        meter = RoleMeter("test", {})
        with request_scope("2024-01-01", RequestCache(), meter):
            for method, args in (
                ("get_stock_data", ("ABC", "2023-01-01", "2024-01-02")),
                ("get_insider_transactions", ("ABC",)), ("get_fundamentals", ("ABC",)),
                ("get_global_news", ("invalid",)), ("get_prediction_markets", ("ABC",)),
            ):
                self.assertIn("DATA_UNAVAILABLE", interface.route_to_vendor(method, *args))
        self.assertEqual(meter.snapshot()["vendor_calls"], 0)

    def test_cache_never_pins_errors(self):
        cache, meter = RequestCache(), RoleMeter("test", {})
        with self.assertRaises(TimeoutError):
            cache.fetch("a", lambda: (_ for _ in ()).throw(TimeoutError()), meter)
        cache.fetch("a", lambda: "DATA_UNAVAILABLE", meter)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: cache.fetch("a", lambda: "ok", meter), range(10)))
        self.assertEqual(responses, ["ok"] * 10)
        self.assertEqual(meter.snapshot()["cache_hits"], 9)


class SummaryTests(unittest.TestCase):
    def test_distinguishes_concurrent_span_from_role_seconds_and_unknown_cost(self):
        from scripts.summarize_execution import summarize
        state = {
            "run_id": "r1", "run_stamp": {"parallel_analysts": True},
            "run_record": {"eligibility": "eligible"},
            "execution_metrics": [
                {"role": "a", "llm_calls": 1, "elapsed_s": 3, "started_at": 10, "cost_usd": 0.04},
                {"role": "b", "llm_calls": 1, "elapsed_s": 2, "started_at": 10, "cost_usd": None},
            ],
        }
        summary, other = summarize([state, state, {**state, "run_id": "r2", "run_stamp": {}}])
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["span_s"], [3])
        self.assertEqual(summary["measured"]["agent_seconds"], 5)
        self.assertEqual(summary["by_role"]["a"]["estimated_usd"], 0.04)
        self.assertIsNone(summary["estimated_usd_per_eligible"])
        self.assertEqual(other["runs"], 1)
