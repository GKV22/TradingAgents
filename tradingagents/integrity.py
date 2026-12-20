"""The manager owns the rating. Independent checks determine eligibility."""
import re

import yaml

from tradingagents.agents.utils.rating import RATINGS_5_TIER, is_do_not_trade, parse_rating
from tradingagents.dataflows.valuation import SPLIT_REASON
from tradingagents.validation import screen

_REPORTS = {"social": "sentiment_report", "news": "news_report",
            "fundamentals": "fundamentals_report", "market": "market_report"}


class _AuditLoader(yaml.SafeLoader):
    """Reject conflicting keys and aliases instead of silently taking the last verdict."""

    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value):
            raise ValueError("duplicate critic field")
        return data

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("unexpected critic reference")
        return super().compose_node(parent, index)


def parse_audit(text):
    blocks = re.findall(r"```ya?ml\s+(.*?)```", text or "", re.I | re.S)
    if len(blocks) != 1 or len(blocks[0]) > 100_000:
        return {}
    try:
        import json
        data = yaml.load(blocks[0], Loader=_AuditLoader)
        json.dumps(data, allow_nan=False)
        summary = data["run_summary"]
        verdict = summary["overall_verdict"]
        if verdict not in ("clean", "minor_issues", "needs_revision", "do_not_trade"):
            return {}
        if not isinstance(data["errors"], list) or not all(
            isinstance(e, dict) and e.get("severity") in ("critical", "major", "moderate", "minor")
            for e in data["errors"]
        ):
            return {}
        decision = data.get("decision", {})
        if not isinstance(decision, dict):
            return {}
        checks = decision.get("required_before_upgrade", [])
        if not isinstance(checks, list) or not all(isinstance(x, str) and x.strip() for x in checks):
            return {}
        return data
    except (yaml.YAMLError, ValueError, TypeError, KeyError, RecursionError):
        return {}


_FACT_REASONS = {
    "disputed revenue": "revenue is disputed",
    "ordinary share basis unresolved": "the share count is unresolved",
    "missing, stale or nonconsecutive reporting periods": "reporting periods are missing, stale or do not match",
    "inconsistent balance sheet date": "the balance sheet is from another period",
    "unverified price or incompatible quote and statement units": "the price or statement currency is unverified",
    SPLIT_REASON: "a later share split is unresolved",
}


def evidence_confidence(state, valuation, audit):
    """How far the inputs can be trusted, set by code from measured checks."""
    facts = state.get("facts") or {}
    model = (state.get("decision_data") or {}).get("valuation") or {}
    low = []
    if not valuation.get("available") or type(valuation.get("expected_pct")) not in (int, float):
        low.append("no valuation upside could be computed")
    low.extend(_FACT_REASONS.get(r, str(r)) for r in facts.get("reasons") or ())
    if model.get("period_end") and facts.get("period_end") and model["period_end"] != facts["period_end"]:
        low.append("the scenario period differs from the latest reported period")
    gap = facts.get("eps_gap_pct")
    if type(gap) in (int, float) and abs(gap) > 5:
        low.append(f"trailing EPS differs from Yahoo's by {abs(gap):.1f}%")
    errors = audit.get("errors", [])
    if not audit or state.get("critic_error"):
        low.append("the critic's review is unreadable")
    elif (audit["run_summary"]["overall_verdict"] == "do_not_trade"
          or any(e["severity"] == "critical" for e in errors)):
        low.append("the critic found a critical error")
    if low:
        return {"level": "Low", "reason": "; ".join(dict.fromkeys(low))}
    verdict = audit["run_summary"]["overall_verdict"]
    missing = []
    review_gap = valuation.get("cross_check_gap_pct")
    if type(review_gap) not in (int, float) or review_gap > 10:
        missing.append("no dated independent review within 10%")
    if (valuation.get("peer") or {}).get("position") != "inside":
        missing.append("base multiple not shown inside the peer range")
    if type(gap) not in (int, float) or abs(gap) > 1:
        missing.append("trailing EPS not confirmed within 1%")
    if verdict not in ("clean", "minor_issues") or any(
            e["severity"] in ("major", "moderate") for e in errors):
        missing.append("the critic found issues")
    if missing:
        return {"level": "Moderate", "reason": "; ".join(missing)}
    return {"level": "High", "reason": "independent review, peers and trailing EPS agree"}


def review(state, valuation):
    text = state.get("final_trade_decision") or ""
    pm = state.get("decision_data") or {}
    rating = pm.get("rating") or parse_rating(text)
    review_text = state.get("analyst_review") or ""
    audit = parse_audit(review_text)
    summary = audit.get("run_summary", {})
    verdict = summary.get("overall_verdict", "unavailable")
    reasons = []
    blocked = bool(pm.get("do_not_trade") or is_do_not_trade(text))
    if blocked:
        reasons.append(pm.get("do_not_trade_reason") or "Portfolio manager restriction")
    if not pm or not isinstance(pm.get("do_not_trade"), bool):
        reasons.append("Unverified free-text decision")
    if not blocked and (pm.get("do_not_trade_reason") or "").strip():
        reasons.append("Restriction reason conflicts with the manager flag")
    if rating not in RATINGS_5_TIER or rating != parse_rating(text):
        reasons.append("Missing or conflicting rating")
    if state.get("run_error"):
        reasons.append("Run interrupted")
    status = pm.get("entry_status")
    if status == "wait":
        reasons.append("Wait for entry conditions")
    elif status != "ready":
        status = "insufficient"
        reasons.append("Insufficient entry information")
    if not state.get("selected_analysts"):
        reasons.append("No analysts recorded")
    expected = [_REPORTS.get(a, a) for a in state.get("selected_analysts", [])]
    expected += ["investment_plan", "trader_investment_plan", "final_trade_decision"]
    sections = {}
    for key in expected:
        content = state.get(key) or ""
        sections[key] = bool(content.strip()) and not re.search(
            r"INCOMPLETE REPORT|free-text fallback|^\s*(?:error|failed|unavailable)\b", content, re.I)
        if not sections[key]:
            reasons.append(f"Missing or incomplete {key}")
    for stage in ("investment_debate_state", "risk_debate_state"):
        if not (state.get(stage) or {}).get("history", "").strip():
            reasons.append(f"Missing {stage}")
    for check in audit.get("decision", {}).get("required_before_upgrade", []):
        reasons.append(f"Critic prerequisite: {check}")
    if state.get("critic_error") or verdict not in ("clean", "minor_issues"):
        reasons.append(f"Critic assessment: {verdict}")
    if verdict == "do_not_trade" or re.search(
        r"(?im)^\s*\**verdict\**\s*:\s*\**\s*do[- ]not[- ]trade", review_text
    ) or any(e["severity"] == "critical" for e in audit.get("errors", [])):
        blocked = True
        reasons.append("Independent critic restriction")
    if any(e["severity"] in ("major", "moderate") for e in audit.get("errors", [])):
        reasons.append("Unresolved critic findings")
    restricted = blocked
    facts = state.get("facts") or {}
    if facts.get("blocked"):
        blocked = True
        reasons.append("Financial evidence failed reconciliation")
    if not facts or not facts.get("price"):
        reasons.append("No verified reference price")
    if valuation.get("blocked"):
        blocked = True
        reasons.extend(valuation.get("reasons") or ["Valuation validation failed"])
    if not valuation:
        reasons.append("Valuation unavailable")
    basis = "unverified"
    if rating == "Hold":
        expected = valuation.get("expected_pct")
        basis = "supported_neutral" if (
            not reasons and not blocked and type(expected) in (float, int)
            and screen(expected, valuation.get("reward_risk"), valuation.get("evidence_step") or 0) == "Hold"
        ) else "unverified_hold"
        if basis == "unverified_hold" and not reasons:
            reasons.append("Neutral outlook lacks reconciled valuation evidence")
    elif not reasons and not blocked:
        basis = "supported_direction"
    rating_basis, unchecked_reason = pm.get("rating_basis"), pm.get("unchecked_reason")
    if not pm:
        rating_basis = "unchecked"
        unchecked_reason = valuation.get("unchecked_reason") or "the decision was plain text"
    return {"view_basis": basis, "run_id": state["run_id"], "rating": rating, "verdict": verdict,
                "eligibility": "blocked" if blocked else "review" if reasons else "eligible",
                "entry_status": "blocked" if blocked else status, "do_not_trade": blocked, "reasons": list(dict.fromkeys(reasons)), "valuation": valuation,
                "evidence_confidence": evidence_confidence(state, valuation, audit),
                "restricted": restricted, "rating_basis": rating_basis, "unchecked_reason": unchecked_reason,
                "sections": sections, "critic": summary, "execution_metrics": state.get("execution_metrics", []),
                "new_rules": 0}
