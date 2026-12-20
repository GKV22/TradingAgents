"""The manager owns the rating. Independent checks determine eligibility."""
import re

import yaml

from tradingagents.agents.utils.rating import RATINGS_5_TIER, is_do_not_trade, parse_rating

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
            not reasons and not blocked and type(expected) in (float,int) and 0 <= expected < 10
        ) else "unverified_hold"
        if basis == "unverified_hold" and not reasons:
            reasons.append("Neutral outlook lacks reconciled valuation evidence")
    elif not reasons and not blocked:
        basis = "supported_direction"
    return {"view_basis": basis, "run_id": state["run_id"], "rating": rating, "verdict": verdict,
                "eligibility": "blocked" if blocked else "review" if reasons else "eligible",
                "entry_status": "blocked" if blocked else status, "do_not_trade": blocked, "reasons": list(dict.fromkeys(reasons)), "valuation": valuation,
                "sections": sections, "critic": summary, "execution_metrics": state.get("execution_metrics", []),
                "new_rules": 0}
