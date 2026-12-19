"""Independent, deterministic checks of a proposed portfolio valuation.

A passed screen is not an order or permission to trade. The execution layer
must still enforce review, evidence quality and any explicit restrictions.
"""
from __future__ import annotations

from datetime import date

from tradingagents.dataflows.valuation import calculate, independent_value, number, select


def screen(expected_pct, ratio, *, risk_approved=False, strong_buy=False):
    """Pilot thresholds in percentage points. None requires a human rating review."""
    if expected_pct >= 25 and strong_buy and ratio is not None and ratio >= 3:
        return "Strong Buy"
    if expected_pct >= 15:
        return "Buy" if ratio is not None and ratio >= 2 else None
    if expected_pct >= 10:
        return "Overweight" if risk_approved else None
    if expected_pct >= 0:
        return "Hold"
    return "Underweight" if expected_pct >= -10 else "Sell"


def _present(value):
    return isinstance(value, str) and value.strip().lower() not in {
        "", "none", "n/a", "unknown", "missing", "unverified", "not available",
    }


def _check_evidence(model, facts, reasons):
    profile = select(facts)["profile"]
    metrics = facts.get("metrics", {})
    required = {
        "bank": ["tangible_book", "capital_ratio", "rote"],
        "reit": ["affo_per_share"],
        "cyclical": ["normalized_eps"],
        "profitable_growth": ["forward_eps"],
        "industrial": ["ebitda"],
        "unprofitable_growth": ["revenue"],
        "dividend": ["dividend_per_share"],
    }
    for field in required[profile]:
        number(metrics.get(field), field, positive=True)
    if profile == "reit" and facts.get("affo_reconciled") is not True:
        reasons.append("Issuer AFFO reconciliation missing")
    if profile == "cyclical" and not _present(facts.get("normalization_period")):
        reasons.append("Document the earnings normalization period")
    if not _present(model.get("selection_reason")):
        reasons.append("Missing method rationale")
    for case in ("bear", "base", "bull"):
        if not all(_present(model[case].get(k)) for k in ("source", "rationale")):
            reasons.append(f"Missing {case} evidence or rationale")


def assess(state, config=None):
    """Validate a single run without fetching a newer price or trusting a model target."""
    reasons = []
    result = {"blocked": True, "reasons": reasons, "targets": {}, "expected_pct": None,
                  "weighted_value": None, "reward_risk": None, "buy_test": False,
                  "method": None, "suggested_rating": None}
    try:
        facts = state.get("facts") or {}
        decision = state.get("decision_data") or {}
        if decision.get("do_not_trade") is True:
            reasons.append(decision.get("do_not_trade_reason") or "Manager restriction")
        if facts.get("blocked") is not False:
            reasons.append("Financial evidence incomplete or disputed")
        if facts.get("ticker") != state["company_of_interest"] or facts.get("as_of") != state["trade_date"]:
            raise ValueError("Instrument or analysis date mismatch")
        as_of = date.fromisoformat(facts["as_of"])
        if date.fromisoformat(facts["price_date"]) > as_of:
            raise ValueError("Future quote")
        frame = select(facts)
        if not frame or state.get("asset_type", "stock") != "stock":
            raise ValueError("No supported company valuation method")
        result.update(frame)
        model = decision.get("valuation")
        if not model:
            raise ValueError("Structured scenarios unavailable")
        if model["method"] != frame["method"]:
            raise ValueError("Selected method overridden without independent review")
        currency = facts.get("currency")
        if (not _present(currency) or len(currency) != 3 or not currency.isalpha()
                or currency != model["currency"]):
            raise ValueError("Missing or inconsistent quote currency")
        if (model["period_end"] != facts.get("period_end")
                or date.fromisoformat(model["period_end"]) > as_of):
            raise ValueError("Missing or inconsistent financial period")
        if model["horizon_months"] != 12:
            raise ValueError("Pilot requires a 12-month forecast")
        checks = (config or {}).get("valuation_reviews", {})
        check = checks.get(facts["ticker"], {}).get(facts["as_of"]) or facts.get("cross_check") or {}
        # Permit a dated reviewer to fill missing sector disclosures, never
        # replace existing observations or silently set missing claims to zero.
        supplement = check.get("evidence")
        if supplement:
            if (not _present(check.get("reviewer")) or not _present(check.get("source"))
                    or check.get("as_of") != facts["as_of"] or check.get("currency") != currency
                    or check.get("period_end") != model["period_end"]):
                raise ValueError("Missing or mismatched evidence metadata")
            facts = dict(facts, metrics=dict(facts.get("metrics") or {}))
            for key, value in supplement.items():
                if key in {"excess_cash", "debt", "preferred", "minority",
                           "affo_reconciled", "normalization_period"}:
                    dest = facts
                elif key in {"forward_eps", "tangible_book", "capital_ratio", "rote",
                             "affo_per_share", "normalized_eps", "dividend_per_share"}:
                    dest = facts["metrics"]
                else:
                    raise ValueError("Unsupported supplemental evidence")
                if dest.get(key) is not None and dest[key] != value:
                    raise ValueError(f"Conflicting {key} evidence")
                dest[key] = value
        _check_evidence(model, facts, reasons)
        result.update(calculate(model, facts))
        # The manager cannot supply its own independent source register.
        register = check.get("scenario_sources") or {}
        for scenario in ("bear", "base", "bull"):
            item = model[scenario]
            if not register.get(scenario) or item.get("source") != register[scenario]:
                reasons.append(f"Unreconciled {scenario} scenario source")
        if check.get("period_end") != model["period_end"] or not _present(check.get("reviewer")):
            reasons.append("Independent review needs a matching financial period and reviewer")
        anchors = {"forward_eps": "forward_eps", "normalized_eps": "normalized_eps",
                   "affo_per_share": "affo_per_share"}
        basis = model["basis"]
        if basis in anchors:
            anchor = facts["metrics"][anchors[basis]]
        else:
            if check.get("base_basis") != basis:
                reasons.append("Independent base units missing or mismatched")
            anchor = check.get("base_metric")
        actual = number(model["base"]["metric"], "base metric", positive=True)
        if actual != number(anchor, "independent base metric", positive=True):
            reasons.append("Base assumption differs from dated evidence")
        result.update(reference_price=facts["price"], currency=currency, horizon_months=12,
                      basis=model["basis"], selection_reason=model.get("selection_reason"))
        expected, ratio = result["expected_pct"], result["reward_risk"]
        risk_approved = check.get("risk_approved") is True and _present(check.get("reviewer"))
        rating = screen(expected, ratio, risk_approved=risk_approved)
        result["suggested_rating"] = rating
        result["buy_test"] = rating == "Buy"
        if (config or {}).get("test_strong_buy") is True:
            result["experimental_rating"] = screen(expected, ratio, strong_buy=True,
                                                   risk_approved=risk_approved)
        if rating is None:
            reasons.append("Risk hurdle unmet or independent risk approval missing")
        elif decision.get("rating") != rating:
            reasons.append("Manager rating differs from the pilot screen")
        if decision.get("price_target") is not None:
            stated = number(decision["price_target"], "manager target")
            if abs(float(stated) - result["weighted_value"]) > 0.01:
                reasons.append("Manager target differs from calculated value")
        if decision.get("rating") in ("Buy", "Overweight") and decision.get("entry_status") == "ready":
            entry = number(decision.get("entry_price"), "entry price", positive=True)
            stop = number(decision.get("stop_loss"), "stop loss", positive=True)
            at_entry = calculate(model, {**facts, "price": entry})
            result["entry_expected_pct"] = at_entry["expected_pct"]
            result["entry_reward_risk"] = at_entry["reward_risk"]
            entry_rating = screen(at_entry["expected_pct"], at_entry["reward_risk"],
                                  risk_approved=risk_approved)
            if entry_rating != decision["rating"] and not (
                    decision["rating"] == "Overweight" and entry_rating == "Buy"):
                reasons.append("Proposed entry fails the rating hurdle")
            if stop >= entry or not _present(decision.get("invalidation")):
                reasons.append("Long entry needs a lower stop and documented invalidation")
        if (decision.get("position_size_pct") is not None
                and not 0 <= number(decision["position_size_pct"], "position size") <= 100):
            reasons.append("Position size outside 0–100%")
        if (check.get("method") != frame["cross_check"] or not _present(check.get("source"))
                or check.get("currency") != currency or check.get("horizon_months") != 12
                or check.get("as_of") != facts["as_of"]):
            reasons.append(f"Independent {frame['cross_check']} reconciliation missing")
        else:
            alternate = independent_value(frame["profile"], check["inputs"], facts)
            result["independent_review"] = check
            result["cross_check_value"] = alternate
            gap = abs(alternate / result["weighted_value"] - 1) * 100
            result["cross_check_gap_pct"] = float(number(gap, "cross-check difference"))
            if gap > 10 + 1e-9:
                reasons.append("Independent valuation differs by more than 10%")
    except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError) as exc:
        reasons.append(str(exc) if isinstance(exc, ValueError) else "Incomplete valuation inputs")
    result["blocked"] = bool(reasons)
    return result
