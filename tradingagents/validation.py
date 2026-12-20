"""Independent, deterministic checks of a proposed portfolio valuation.

A passed screen is not an order or permission to trade. The execution layer
must still enforce review, evidence quality and any explicit restrictions.
"""
from __future__ import annotations

import logging
from datetime import date

from tradingagents.dataflows.valuation import (
    calculate,
    independent_value,
    number,
    select,
    value as scenario_value,
)

logger = logging.getLogger(__name__)


_LADDER = ("Sell", "Underweight", "Hold", "Overweight", "Buy")


def screen(expected_pct, ratio, evidence=0, *, strong_buy=False):
    """Pilot rating from the expected upside in percentage points. Never None.

    Evidence moves the starting rating one step. It never decides whether a stock may trade."""
    if expected_pct >= 25 and strong_buy and ratio is not None and ratio >= 3:
        return "Strong Buy"
    can_buy = ratio is None or ratio >= 2
    if expected_pct >= 15:
        start = 4 if can_buy else 3
    elif expected_pct >= 10:
        start = 3
    elif expected_pct >= 0:
        start = 2
    else:
        start = 1 if expected_pct >= -10 else 0
    step = (evidence > 0) - (evidence < 0)
    level = min(max(start + step, 0), 4)
    if level == 4 and not can_buy:
        level = 3
    return _LADDER[level]


def hurdle_met(expected_pct, ratio, approved):
    """PR #14's trading hurdle, kept apart from the rating itself."""
    if expected_pct >= 15:
        return ratio is not None and ratio >= 2
    return bool(approved) if expected_pct >= 10 else True


def rate(model, facts, asset_type="stock"):
    """value() plus the starting rating, the evidence step read from facts and the final rating."""
    out = scenario_value(model, facts, asset_type)
    step = 0
    try:
        raw = facts["evidence"]["step"]
        step = raw if type(raw) is int and raw in (-1, 0, 1) else 0
    except Exception:  # noqa: BLE001 - older runs have no evidence and it may be malformed
        pass
    out["evidence_step"] = step
    out["start_rating"] = out["suggested_rating"] = None
    if out.get("available"):
        try:
            out["start_rating"] = screen(out["expected_pct"], out["reward_risk"])
            out["suggested_rating"] = screen(out["expected_pct"], out["reward_risk"], step)
        except Exception:  # noqa: BLE001 - a rating failure never loses the decision
            logger.exception("Rating failed")
    return out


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
        try:
            number(metrics.get(field), field, positive=True)
        except ValueError as exc:
            reasons.append(str(exc))
    if profile == "reit" and facts.get("affo_reconciled") is not True:
        reasons.append("Issuer AFFO reconciliation missing")
    if profile == "cyclical" and not _present(facts.get("normalization_period")):
        reasons.append("Document the earnings normalization period")
    if not _present(model.get("selection_reason")):
        reasons.append("Missing method rationale")
    for case in ("bear", "base", "bull"):
        if not all(_present(model[case].get(k)) for k in ("source", "rationale")):
            reasons.append(f"Missing {case} evidence or rationale")


def _apply_value(result, out):
    """Replace everything the previous value() call put in the result with the new call's."""
    for key in result.pop("_value_keys", ()):
        result.pop(key, None)
    result.update(result.pop("_value_prior", {}))
    result.update(targets={}, expected_pct=None, weighted_value=None, reward_risk=None)
    result["_value_prior"] = {k: result[k] for k in out if k in result}
    result.update(out)
    result["_value_keys"] = tuple(out)


def assess(state, config=None):
    """Validate a single run without fetching a newer price or trusting a model target."""
    reasons = []
    result = {"blocked": True, "reasons": reasons, "targets": {}, "expected_pct": None,
                  "weighted_value": None, "reward_risk": None, "buy_test": False,
                  "method": None, "suggested_rating": None, "available": False}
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
        if frame.get("rating_only"):
            reasons.append(frame["rating_only"])
        model = decision.get("valuation")
        if not model:
            raise ValueError("Structured scenarios unavailable")
        if model["method"] != frame["method"]:
            raise ValueError("Selected method overridden without independent review")
        # Missing proof blocks trading, never the arithmetic.
        _apply_value(result, rate(model, facts, state.get("asset_type", "stock")))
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
            _apply_value(result, rate(model, facts, state.get("asset_type", "stock")))
        _check_evidence(model, facts, reasons)
        if not result["available"]:
            raise ValueError(result["unchecked_reason"])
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
        approved = check.get("risk_approved") is True and _present(check.get("reviewer"))
        start, rating = result["start_rating"], result["suggested_rating"]
        result["buy_test"] = rating == "Buy"
        if (config or {}).get("test_strong_buy") is True and hurdle_met(expected, ratio, approved):
            result["experimental_rating"] = screen(expected, ratio, strong_buy=True)
        if not hurdle_met(expected, ratio, approved) or (rating == "Overweight" and not approved):
            reasons.append("Risk hurdle unmet or independent risk approval missing")
        if rating is None:
            reasons.append("Rating unavailable")
        elif decision.get("rating") != rating or (
                decision.get("manager_rating") is not None and decision["manager_rating"] != rating):
            reasons.append("Manager rating differs from the pilot screen")
        # A revised forecast cannot erase a conflicting target in the original answer.
        answers = decision.get("manager_answers") or []
        if answers:
            original = answers[0].get("price_target")
            if original is not None and abs(float(number(original, "original target")) - result["weighted_value"]) > 0.01:
                reasons.append("Original manager target conflicts with valuation; independent review required")
        for key in ("price_target", "manager_price_target"):
            if decision.get(key) is not None:
                stated = number(decision[key], "manager target")
                if abs(float(stated) - result["weighted_value"]) > 0.01:
                    reasons.append("Manager target differs from calculated value")
                    break
        entry_failed = False
        if decision.get("entry_status") == "ready" and (
                {start, rating, decision.get("rating")} & {"Buy", "Overweight"}):
            entry = number(decision.get("entry_price"), "entry price", positive=True)
            stop = number(decision.get("stop_loss"), "stop loss", positive=True)
            at_entry = calculate(model, {**facts, "price": entry})
            result["entry_expected_pct"] = at_entry["expected_pct"]
            result["entry_reward_risk"] = at_entry["reward_risk"]
            # No evidence at the entry price: bad news must not make the entry bar easier.
            entry_rating = screen(at_entry["expected_pct"], at_entry["reward_risk"])
            needed = max(_LADDER.index(start), _LADDER.index(rating))
            if (entry_rating not in _LADDER or _LADDER.index(entry_rating) < needed
                    or not hurdle_met(at_entry["expected_pct"], at_entry["reward_risk"], approved)):
                reasons.append("Proposed entry fails the rating hurdle")
                entry_failed = True
            if stop >= entry or not _present(decision.get("invalidation")):
                reasons.append("Long entry needs a lower stop and documented invalidation")
        if rating != start and not entry_failed:
            # PR #14 had no evidence step: a rating the evidence moved is shown but never cleared.
            reasons.append("Evidence moved the rating; not cleared for trading")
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
    reasons.extend(f"Not reported, assumed for the arithmetic: {item}"
                   for item in result.get("assumed", ()))
    result.pop("_value_keys", None)
    result.pop("_value_prior", None)
    result["blocked"] = bool(reasons)
    return result
