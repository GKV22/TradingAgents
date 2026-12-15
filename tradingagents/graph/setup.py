# TradingAgents/graph/setup.py

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from tradingagents.agents import (
    create_aggressive_debator,
    create_bear_researcher,
    create_bull_researcher,
    create_conservative_debator,
    create_fundamentals_analyst,
    create_market_analyst,
    create_msg_delete,
    create_neutral_debator,
    create_news_analyst,
    create_portfolio_manager,
    create_report_critic,
    create_research_manager,
    create_sentiment_analyst,
    create_trader,
)
from tradingagents.agents.utils.agent_states import AgentState

from .analyst_execution import build_analyst_execution_plan
from .conditional_logic import ConditionalLogic

# Every target a shared conditional router can return. Each edge driven by the
# router maps all of them, so a fall-through return (e.g. under prompt/i18n/
# refactor drift in the speaker labels) can never hit a missing path_map entry
# and crash LangGraph mid-run (#1088).
DEBATE_PATH_MAP = {
    "Bull Researcher": "Bull Researcher",
    "Bear Researcher": "Bear Researcher",
    "Research Manager": "Research Manager",
}
RISK_ANALYSIS_PATH_MAP = {
    "Aggressive Analyst": "Aggressive Analyst",
    "Conservative Analyst": "Conservative Analyst",
    "Neutral Analyst": "Neutral Analyst",
    "Portfolio Manager": "Portfolio Manager",
}


class GraphSetup:
    """Handles the setup and configuration of the agent graph."""

    def __init__(
        self,
        role_llms: dict[str, Any],
        tool_nodes: dict[str, ToolNode],
        conditional_logic: ConditionalLogic,
    ):
        """Initialize with required components."""
        self.role_llms = role_llms
        self.tool_nodes = tool_nodes
        self.conditional_logic = conditional_logic

    def setup_graph(self, selected_analysts=("market", "social", "news", "fundamentals")):
        """Set up and compile the agent workflow graph.

        Args:
            selected_analysts (list): List of analyst types to include. Options are:
                - "market": Market analyst
                - "social": Social media analyst
                - "news": News analyst
                - "fundamentals": Fundamentals analyst
        """
        plan = build_analyst_execution_plan(selected_analysts)

        llms = self.role_llms
        analyst_factories = {
            "market": lambda: create_market_analyst(llms["analysts"]),
            "social": lambda: create_sentiment_analyst(llms["analysts"]),
            "news": lambda: create_news_analyst(llms["analysts"]),
            "fundamentals": lambda: create_fundamentals_analyst(llms["analysts"]),
        }

        # Create researcher and manager nodes
        bull_researcher_node = create_bull_researcher(llms["bull_researcher"])
        bear_researcher_node = create_bear_researcher(llms["bear_researcher"])
        research_manager_node = create_research_manager(llms["research_manager"])
        trader_node = create_trader(llms["trader"])

        # Create risk analysis nodes
        aggressive_analyst = create_aggressive_debator(llms["debators"])
        neutral_analyst = create_neutral_debator(llms["debators"])
        conservative_analyst = create_conservative_debator(llms["debators"])
        portfolio_manager_node = create_portfolio_manager(llms["portfolio_manager"])
        report_critic_node = create_report_critic(llms.get("report_critic", llms["portfolio_manager"]))

        # Create workflow
        workflow = StateGraph(AgentState)

        from tradingagents.run_record import measured, finish
        parallel = getattr(self, "parallel", False)

        def isolated(spec, analyst):
            # Each branch has its own message reducer and tool results. No messages
            # or non-analyst fields are merged back into the parent conversation.
            private = StateGraph(AgentState)
            private.add_node(spec.agent_node, analyst)
            private.add_node(spec.tool_node, self.tool_nodes[spec.key])
            private.add_edge(START, spec.agent_node)
            private.add_conditional_edges(
                spec.agent_node, getattr(self.conditional_logic, f"should_continue_{spec.key}"),
                {spec.tool_node:spec.tool_node, spec.clear_node:END})
            private.add_edge(spec.tool_node, spec.agent_node)
            graph = private.compile(checkpointer=False)

            def branch(state):
                result = graph.invoke(dict(state, messages=[("human",state["company_of_interest"])]))
                return {spec.report_key:result[spec.report_key]}
            return branch

        for spec in plan.specs:
            agent = analyst_factories[spec.key]()
            if parallel:
                agent = isolated(spec, agent)
            else:
                workflow.add_node(spec.clear_node, create_msg_delete())
                workflow.add_node(spec.tool_node, self.tool_nodes[spec.key])
            workflow.add_node(spec.agent_node, measured(spec.agent_node, agent))

        # Add other nodes
        workflow.add_node("Bull Researcher", measured("Bull Researcher", bull_researcher_node))
        workflow.add_node("Bear Researcher", measured("Bear Researcher", bear_researcher_node))
        workflow.add_node("Research Manager", measured("Research Manager", research_manager_node))
        workflow.add_node("Trader", measured("Trader", trader_node))
        workflow.add_node("Aggressive Analyst", measured("Aggressive Analyst", aggressive_analyst))
        workflow.add_node("Neutral Analyst", measured("Neutral Analyst", neutral_analyst))
        workflow.add_node("Conservative Analyst", measured("Conservative Analyst", conservative_analyst))
        workflow.add_node("Portfolio Manager", measured("Portfolio Manager", portfolio_manager_node))
        workflow.add_node("Report Critic", measured("Report Critic", report_critic_node))

        def record(state):
            result = finish(state)
            memory = getattr(self, "memory", None)
            if memory and state.get("audit",{}).get("mode") == "live":
                from tradingagents.evaluator import sync_memory
                memory.store_decision(ticker=state["company_of_interest"], trade_date=state["trade_date"],
                                      final_trade_decision=state["final_trade_decision"],
                                      rating=result["run_record"]["rating"])
                sync_memory(memory)
            return result
        workflow.add_node("Record decision", record)
        # Define edges
        if parallel:
            for spec in plan.specs:
                workflow.add_edge(START, spec.agent_node)
            workflow.add_edge([spec.agent_node for spec in plan.specs], "Bull Researcher")
        else:
            # Start with the first analyst
            workflow.add_edge(START, plan.specs[0].agent_node)

            # Connect analysts in sequence
            for i, spec in enumerate(plan.specs):
                current_analyst = spec.agent_node
                current_tools = spec.tool_node
                current_clear = spec.clear_node

                # Add conditional edges for current analyst
                workflow.add_conditional_edges(
                    current_analyst,
                    getattr(self.conditional_logic, f"should_continue_{spec.key}"),
                    [current_tools, current_clear],
                )
                workflow.add_edge(current_tools, current_analyst)

                # Connect to next analyst or to Bull Researcher if this is the last analyst
                if i < len(plan.specs) - 1:
                    workflow.add_edge(current_clear, plan.specs[i + 1].agent_node)
                else:
                    workflow.add_edge(current_clear, "Bull Researcher")

        # Both research-debate edges share the complete DEBATE_PATH_MAP (#1088).
        for debate_node in ("Bull Researcher", "Bear Researcher"):
            workflow.add_conditional_edges(
                debate_node,
                self.conditional_logic.should_continue_debate,
                DEBATE_PATH_MAP,
            )
        workflow.add_edge("Research Manager", "Trader")
        workflow.add_edge("Trader", "Aggressive Analyst")
        # All three risk edges share the complete RISK_ANALYSIS_PATH_MAP (#1088).
        for risk_node in ("Aggressive Analyst", "Conservative Analyst", "Neutral Analyst"):
            workflow.add_conditional_edges(
                risk_node,
                self.conditional_logic.should_continue_risk_analysis,
                RISK_ANALYSIS_PATH_MAP,
            )

        workflow.add_edge("Portfolio Manager", "Report Critic")
        workflow.add_edge("Report Critic", "Record decision")
        workflow.add_edge("Record decision", END)

        return workflow
