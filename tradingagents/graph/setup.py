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
from .execution import Execution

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
        config: dict | None = None,
    ):
        """Initialize with required components."""
        self.config = config or {}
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

        if len({s.key for s in plan.specs}) != len(plan.specs):
            raise ValueError("duplicate analyst key")
        execution = Execution(self.config)
        parallel = self.config.get("parallel_analysts", False)
        if type(parallel) is not bool:
            raise ValueError("parallel_analysts must be a boolean")
        opener = self.config.get("debate_opener", "bull")
        if opener not in ("bull", "bear"):
            raise ValueError("debate_opener must be bull or bear")
        first = "Bull Researcher" if opener == "bull" else "Bear Researcher"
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

        for spec in plan.specs:
            analyst = analyst_factories[spec.key]()
            tools = self.tool_nodes[spec.key]
            router = getattr(self.conditional_logic, f"should_continue_{spec.key}")
            if parallel:
                workflow.add_node(spec.agent_node, execution.isolated(spec, analyst, tools, router))
                workflow.add_edge(START, spec.agent_node)
            else:
                workflow.add_node(spec.agent_node, execution.measure(spec.agent_node, analyst))
                workflow.add_node(spec.tool_node, execution.measure(spec.agent_node, tools))
                workflow.add_node(spec.clear_node, create_msg_delete())
                workflow.add_conditional_edges(spec.agent_node, router, [spec.tool_node, spec.clear_node])
                workflow.add_edge(spec.tool_node, spec.agent_node)

        for role, node in (
            ("Bull Researcher", bull_researcher_node),
            ("Bear Researcher", bear_researcher_node),
            ("Research Manager", research_manager_node),
            ("Trader", trader_node),
            ("Aggressive Analyst", aggressive_analyst),
            ("Neutral Analyst", neutral_analyst),
            ("Conservative Analyst", conservative_analyst),
            ("Portfolio Manager", portfolio_manager_node),
            ("Report Critic", report_critic_node),
        ):
            workflow.add_node(role, execution.measure(role, node))

        if parallel:
            # A single all-of barrier prevents a partial or repeated research debate.
            workflow.add_edge([spec.agent_node for spec in plan.specs], first)
        else:
            workflow.add_edge(START, plan.specs[0].agent_node)
            for left, right in zip(plan.specs, plan.specs[1:], strict=False):
                workflow.add_edge(left.clear_node, right.agent_node)
            workflow.add_edge(plan.specs[-1].clear_node, first)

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
        workflow.add_edge("Report Critic", END)

        return workflow
