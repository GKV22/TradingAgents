"""Reusable decision records for library, CLI and web. No provider credentials."""
import json
import logging
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from langchain_core.callbacks import get_usage_metadata_callback

from .audit import atomic, now
from .agents.utils.rating import parse_rating
from .dataflows.valuation import frame
from .outcomes import benchmark_for
from .policy_store import POLICY_MEMORY_DIR, load_approved_policies
from .validation import summary, validate

logger = logging.getLogger(__name__)
ROLES = ("market","news","fundamentals","social","bull","bear","research_manager",
         "trader","aggressive","conservative","neutral","portfolio_manager","critic")
REPORTS = ("market_report","news_report","fundamentals_report","sentiment_report",
           "investment_plan","trader_investment_plan","final_trade_decision","analyst_review")


def new_audit(ticker, day, mode, facts, macro, tags, config, selected):
    roles = [r for r in ROLES if r not in ROLES[:4] or r in selected]
    ids = {r: [] for r in roles}
    rules = {r:load_approved_policies(tags, role=r, ids=ids[r]) for r in roles}
    models = {k:config.get(k) for k in ("llm_provider","deep_think_llm","quick_think_llm",
                                        "max_debate_rounds","max_risk_discuss_rounds","parallel_analysts")}
    models["roles"] = {role:{k:spec.get(k) for k in ("model","provider")}
                       for role,spec in (config.get("agent_llms") or {}).items() if isinstance(spec,dict)}
    settings = dict(config)
    if settings.get("valuation_profile","auto") == "auto":
        if "banks" in tags:
            settings["valuation_profile"] = "bank"
        elif "reits" in tags:
            settings["valuation_profile"] = "reit"
    captured = now()
    return dict(version=1, run_id=uuid4().hex, ticker=ticker, date=day, mode=mode, captured_at=captured,
                cutoff=captured if mode=="live" else day+" (end of filing day, date precision)",
                execution="Reference close only. No order or fill assumed.",
                facts=facts, frame=frame(facts,settings), macro=macro, policies=rules, role_policy_ids=ids,
                models=models, benchmark=benchmark_for(ticker, config))


def measured(name, node):
    def step(state):
        start = perf_counter()
        with get_usage_metadata_callback() as usage:
            result = node(state)
        meta = usage.usage_metadata
        cost = dict(step=name, seconds=round(perf_counter()-start,4),
                    tokens=sum(v.get("total_tokens",0) for v in meta.values()) if meta else None)
        return dict(result, metrics=[cost])
    return step


def sections(state):
    return [(title, text) for title,text in (
        ("Decision summary", summary(state)),
        ("Portfolio Manager",state.get("final_trade_decision")),
        ("Independent review",state.get("analyst_review")),
        ("Research Manager",state.get("investment_plan")),
        ("Trader",state.get("trader_investment_plan")),
        ("Appendix · Fact sheet",state.get("fact_sheet")),
        ("Market",state.get("market_report")),("Fundamentals",state.get("fundamentals_report")),
        ("News",state.get("news_report")),("Sentiment",state.get("sentiment_report")),
        ("Research debate",state.get("investment_debate_state",{}).get("history")),
        ("Risk debate",state.get("risk_debate_state",{}).get("history"))) if text]


def finish(state):
    from . import evaluator
    audit = state.get("audit")
    if not audit:
        return {}
    run_id = audit["run_id"]
    record = {k:state.get(k) for k in (*REPORTS, "audit","research_data","decision_data","critic_data",
                                      "validation","metrics","investment_debate_state","risk_debate_state",
                                      "fact_sheet","instrument_context","past_context","asset_type")}
    record["summary"] = summary(state)
    record["completed_at"] = now()
    path = POLICY_MEMORY_DIR / "runs" / (run_id+".json")
    atomic(path, record)
    decision = state.get("decision_data",{})
    ctx = dict(decision_data=decision, validation=state.get("validation",{}),
               critic_data=state.get("critic_data",{}), mode=audit["mode"],
               benchmark=audit["benchmark"], horizon_months=audit["frame"]["horizon_months"],
               decision_price=audit["facts"].get("price"),
               policy_ids=sorted({pid for ids in audit["role_policy_ids"].values() for pid in ids}))
    rating = decision.get("rating") or parse_rating(state.get("final_trade_decision",""))
    status = dict(run_id=run_id, rating=rating, summary=record["summary"])
    if not (evaluator.CASES_DIR / (run_id+".json")).exists():
        try:
            log = evaluator.evaluate_run(run_id, audit["ticker"], audit["date"],
                                         state.get("analyst_review",""),state.get("final_trade_decision",""),ctx)
            status.update(verdict=log["overall_verdict"],
                          new_rules=sum(e.get("reusable_rule") is True for e in log["errors"]))
        except Exception as exc:
            logger.exception("Evaluation incomplete for %s",run_id)
            status["error"] = type(exc).__name__
    try:
        evaluator.record_due_outcomes()
    except Exception as exc:
        logger.warning("Outcome refresh deferred (%s)",type(exc).__name__)
    return {"run_record":status}


def replay(path):
    """Recompute controls and render the frozen decision without any live retrieval."""
    state = json.loads(Path(path).read_text(encoding="utf8"))
    state["audit"]["mode"] = "replay"
    state["validation"] = validate(state["audit"]["frame"],state["decision_data"],state["research_data"])
    state["summary"] = summary(state)
    return state


def diagnostics(mode=None):
    from collections import defaultdict
    from statistics import mean
    timings = defaultdict(list)
    tokens = defaultdict(list)
    runs = flagged = fallbacks = 0
    for path in (POLICY_MEMORY_DIR/"runs").glob("*.json"):
        try:
            run = json.loads(path.read_text(encoding="utf8"))
            if mode and run["audit"]["mode"] != mode:
                continue
            for step in run.get("metrics") or []:
                timings[step["step"]].append(float(step["seconds"]))
                if step.get("tokens") is not None:
                    tokens[step["step"]].append(int(step["tokens"]))
            flagged += bool(run["validation"]["warnings"])
            fallbacks += not bool(run.get("decision_data"))
            runs += 1
        except (ValueError, TypeError, KeyError, OSError):
            continue
    steps = [dict(name=k, seconds=round(mean(v),2), calls=len(v),
                  tokens=round(mean(tokens[k])) if tokens[k] else None) for k,v in timings.items()]
    return dict(runs=runs, flagged=flagged, fallbacks=fallbacks,
                steps=sorted(steps,key=lambda s:-s["seconds"]))
