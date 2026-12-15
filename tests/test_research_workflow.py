"""Whole-graph checks with deterministic provider responses, no credentials or live traffic."""
import json
from datetime import date

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from tradingagents import evaluator, run_record
from tradingagents.graph.setup import GraphSetup
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.propagation import Propagator
from tradingagents.agents.critics.report_critic import Review
from tradingagents.agents.schemas import PortfolioDecision, ResearchPlan, TraderProposal, SentimentReport


@pytest.fixture
def storage(tmp_path,monkeypatch):
    for name in ("CASES_DIR","CANDIDATES_DIR","POLICIES_DIR","POLICY_MEMORY_DIR"):
        monkeypatch.setattr(evaluator,name,tmp_path/name)
    monkeypatch.setattr(evaluator,"EVAL_LOG",tmp_path/"log")
    monkeypatch.setattr(run_record,"POLICY_MEMORY_DIR",tmp_path)
    monkeypatch.setattr(evaluator,"record_due_outcomes",lambda:0)
    monkeypatch.setattr(run_record,"load_approved_policies",lambda *a,**kw:"")
    return tmp_path


@pytest.mark.parametrize("parallel",[False,True])
@pytest.mark.parametrize("mode",["historical","live"])
def test_all_roles(storage,parallel,mode,monkeypatch):
    data = dict(new_buyer="Wait",existing_holder="Maintain",confidence=3,horizon_months=12,
                entry_trigger="On confirmation",fundamental_invalidation="Falling revenue",
                size_pct_normal=40,stop=80,scenarios=[
                    dict(case=c,multiple=m,probability=p,metric="trailing_eps")
                    for c,m,p in zip(("bear","base","bull"),(8,11,15),(25,50,25))])
    answers = {
        SentimentReport:dict(overall_band="Neutral",overall_score=5,confidence="low",narrative="No data"),
        ResearchPlan:dict(recommendation="Hold",rationale="R",strategic_actions="S",**data),
        TraderProposal:dict(action="Hold",reasoning="No new position"),
        PortfolioDecision:dict(rating="Hold",executive_summary="Monitor",investment_thesis="Evidence",**data),
        Review:dict(run_summary=dict(overall_verdict="clean",confidence_in_report=4,
                                     confidence_in_recommendation=3),reasoning="checked",errors=[],
                    required_before_upgrade=[]),
    }
    def structured(schema):
        return RunnableLambda(lambda _: schema.model_validate(answers[schema]))
    llm = RunnableLambda(lambda _: AIMessage(content="Evidence from the snapshot. "*22))
    llm.with_structured_output = structured
    from tradingagents.agents.analysts import sentiment_analyst as social
    from langchain_core.messages import ToolMessage
    from types import SimpleNamespace
    monkeypatch.setattr(social,"get_news",SimpleNamespace(func=lambda *a:"none"))
    monkeypatch.setattr(social,"fetch_stocktwits_messages",lambda *a,**k:"none")
    monkeypatch.setattr(social,"fetch_reddit_posts",lambda *a:"none")
    def bind(tools):
        name=tools[0].name
        def reply(value):
            messages=value.to_messages()
            history=[m for m in messages if isinstance(m,ToolMessage)]
            if not history:
                return AIMessage(content="", tool_calls=[dict(name=name,id=name,args={})])
            assert len(history)==1 and history[0].content==name
            return AIMessage(content="Test evidence. "*40)
        return RunnableLambda(reply)
    llm.bind_tools=bind
    keys = ("market","news","social","fundamentals")
    roles = dict.fromkeys(("analysts","bull_researcher","bear_researcher","research_manager",
                           "trader","debators","portfolio_manager","report_critic"),llm)
    def unexpected(state):
        assert mode=="live"
        call=state["messages"][-1].tool_calls[0]
        return {"messages":[ToolMessage(content=call["name"], tool_call_id=call["id"])]}
    setup = GraphSetup(roles,dict.fromkeys(keys,unexpected),ConditionalLogic())
    setup.parallel = parallel
    state = Propagator().create_initial_state("ABC","2025-01-01")
    state["audit"] = run_record.new_audit("ABC","2025-01-01",mode,
        dict(price=100,trailing_eps=10,atr=5),{},[],{"api_key":"must-never-leak"},keys)
    final = setup.setup_graph(keys).compile().invoke(state)
    assert final["decision_data"]["rating"] == "Hold"
    assert final["validation"]["warnings"] == []
    assert final["critic_data"]["run_summary"]["overall_verdict"] == "clean"
    assert len(final["metrics"]) == (16 if mode=="live" and not parallel else 13)
    assert len(run_record.diagnostics()["steps"]) == 13
    from tradingagents.reporting import write_report_tree
    report = write_report_tree(final,"ABC",storage/"reports").read_text(encoding="utf8")
    assert report.index("Decision summary") < report.index("Portfolio Manager") < report.index("Research debate")
    assert report.index("### Bull Analyst") < report.index("### Bear Analyst")
    assert final["investment_debate_state"]["count"] == 2
    assert final["risk_debate_state"]["count"] == 3
    assert all(final[k] for k in run_record.REPORTS)
    [bundle] = (storage/"runs").glob("*.json")
    assert "must-never-leak" not in bundle.read_text(encoding="utf8")
    assert run_record.replay(bundle)["validation"] == final["validation"]
    [case] = evaluator.CASES_DIR.glob("*.json")
    assert json.loads(case.read_text(encoding="utf8"))["original_action"] == "Hold"


def test_conflicting_critic(storage):
    evaluator.evaluate_run("sample","ABC",date.today().isoformat(),"","Rating: Buy",
                           dict(critic_data={"decision":{"original_action":"Sell"}},
                                decision_data={"rating":"Overweight"}))
    case = json.loads((evaluator.CASES_DIR/"sample.json").read_text(encoding="utf8"))
    assert (case["original_action"],case["critic_action"]) == ("Overweight","Sell")

