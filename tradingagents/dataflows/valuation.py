"""Company valuation methods and scenario math. Monetary aggregates use whole currency units."""
from __future__ import annotations

import logging
import math
from decimal import Decimal

logger = logging.getLogger(__name__)

PROFILES = {
    "profitable_growth": ("forward_pe", "discounted cash flow"),
    "industrial": ("ev_ebitda", "discounted cash flow"),
    "bank": ("price_tangible_book", "residual income"),
    "reit": ("price_affo", "net asset value"),
    "unprofitable_growth": ("ev_revenue", "revenue and margin path to profit"),
    "cyclical": ("normalized_pe", "midcycle EV/EBITDA"),
    "dividend": ("dividend_discount", "free cash flow yield"),
}
BASES = {
    "forward_pe": ("forward_eps", "common_earnings"),
    "normalized_pe": ("normalized_eps",),
    "price_tangible_book": ("tangible_book_per_share",),
    "price_affo": ("affo_per_share",),
    "ev_revenue": ("revenue",),
    "ev_ebitda": ("ebitda",),
    "dividend_discount": ("next_dividend_per_share",),
}


def number(value, name, *, positive=False):
    if type(value) not in (int, float, Decimal) or not math.isfinite(value):
        raise ValueError(f"Missing or invalid {name}")
    if positive and value <= 0:
        raise ValueError(f"Nonpositive {name}")
    return Decimal(str(value))


NOT_CLEARED = "Valuation method not cleared for trading: "
FEE_INDUSTRIES = ("insurance brokers", "asset management", "real estate services")


def select(facts):
    """Rank business models before the manager supplies scenario assumptions."""
    metrics = facts.get("metrics") or {}
    sector = str(facts.get("sector") or "").lower()
    industry = str(facts.get("industry") or "").lower()
    sic = str(facts.get("sic") or "")[:3]
    profile = facts.get("business_profile")
    if not isinstance(profile, str):
        # PR #14 auto-detected only for a falsy profile; any other non-text value got no method.
        profile = "unsupported" if profile else None
    rating_only = None  # a method PR #14 would not have chosen may rate but never clear a trade

    def positive(key):
        val = metrics.get(key)
        return type(val) in (float, int) and val > 0 and math.isfinite(val)

    if "reit" in industry or str(facts.get("sic")) == "6798":
        profile = "reit"
    elif "bank" in industry or sic in {"602", "603"}:
        profile = "bank"
    elif not profile:
        if any(x in industry for x in ("steel", "oil & gas", "mining", "aluminum")):
            profile = "cyclical"
        elif (sector in ("financial services", "financials", "real estate")
              and industry not in FEE_INDUSTRIES):
            return {}
        elif "industrial" in sector and positive("ebitda"):
            profile = "industrial"
        elif positive("eps"):
            profile = "profitable_growth"
        elif (positive("revenue") and type(metrics.get("earnings")) in (int, float)
              and metrics["earnings"] < 0):
            profile = "unprofitable_growth"
        elif (metrics.get("eps") is None and positive("forward_eps")
              and not (type(metrics.get("earnings")) in (int, float) and metrics["earnings"] < 0)
              and (industry in FEE_INDUSTRIES or not positive("dividend_per_share"))):
            profile = "profitable_growth"
            rating_only = NOT_CLEARED + "trailing EPS unverified"
        elif positive("dividend_per_share"):
            profile = "dividend"
        if (profile in PROFILES and profile != "cyclical" and industry in FEE_INDUSTRIES
                and sector in ("financial services", "financials", "real estate")):
            rating_only = NOT_CLEARED + "fee business"
    if not isinstance(profile, str) or profile not in PROFILES:
        return {}
    method, cross_check = PROFILES[profile]
    frame = {"profile": profile, "method": method, "bases": list(BASES[method]),
             "cross_check": cross_check, "sector": sector, "industry": industry}
    if rating_only:
        frame["rating_only"] = rating_only
    return frame


def target(method, basis, case, facts):
    """Value a single scenario, keeping enterprise, equity and per-share bases disjoint."""
    if not isinstance(method, str) or basis not in BASES.get(method, ()):
        raise ValueError("Incompatible valuation method and unit basis")
    metric = number(case.get("metric"), basis, positive=True)
    if method == "dividend_discount":
        discount = number(case.get("discount_rate"), "discount rate", positive=True)
        growth = number(case.get("growth_rate"), "perpetual growth")
        if case.get("multiple") is not None or not -1 < growth < discount:
            raise ValueError("Dividend discount requires growth below discount and no multiple")
        return metric / (discount - growth)
    if any(case.get(k) is not None for k in ("discount_rate", "growth_rate")):
        raise ValueError("Rate and multiple methods cannot be mixed")
    value = metric * number(case.get("multiple"), "multiple", positive=True)
    if basis in {"ebitda", "revenue"}:
        # Net cash alone cannot prove the absence of preferred and minority claims.
        for key, sign in (("excess_cash", 1), ("debt", -1), ("preferred", -1), ("minority", -1)):
            amount = number(facts.get(key), key)
            if amount < 0:
                raise ValueError(f"Negative {key}")
            value += sign * amount
    if basis in {"common_earnings", "ebitda", "revenue"}:
        value /= number(facts.get("diluted_shares"), "diluted shares", positive=True)
    if value <= 0:
        raise ValueError("No positive common equity value")
    return value


def calculate(model, facts):
    price = number(facts.get("price"), "reference price", positive=True)
    method, basis = model["method"], model["basis"]
    targets, weights = {}, {}
    for name in ("bear", "base", "bull"):
        case = model[name]
        weights[name] = number(case["weight_pct"], "probability")
        if weights[name] < 0:
            raise ValueError("Negative probability")
        targets[name] = target(method, basis, case, facts)
    if sum(weights.values()) != 100:
        raise ValueError("Probabilities must total 100%")
    if not targets["bear"] <= targets["base"] <= targets["bull"]:
        raise ValueError("Scenario targets out of order")
    total = sum(targets[k] * weights[k] for k in weights) / 100
    downside, upside = price - targets["bear"], targets["bull"] - price
    ratio = upside / downside if downside > 0 and upside > 0 else None
    outputs = {"weighted_value": total, "expected_pct": (total - price) * 100 / price,
                   "bear_pct": -downside * 100 / price, "bull_pct": upside * 100 / price}
    if ratio is not None:
        outputs["reward_risk"] = ratio
    if any(not math.isfinite(float(x)) for x in (*outputs.values(), *targets.values())):
        raise ValueError("Non-finite scenario result")
    return {"reward_risk": None, **{k: float(v) for k, v in outputs.items()},
            "targets": {k: float(v) for k, v in targets.items()}}


METRIC_SOURCE = {"forward_eps": "metrics", "ebitda": "metrics", "revenue": "metrics",
                 "normalized_eps": "metrics", "affo_per_share": "metrics",
                 "tangible_book_per_share": "facts"}
SPLIT_REASON = "post-period share split requires restatement"


def base_metric(facts, basis):
    """The exact dated figure a base case must match, unrounded; None for any other basis."""
    where = METRIC_SOURCE.get(basis)
    if where is None or not isinstance(facts, dict):
        return None
    source = facts.get("metrics") if where == "metrics" else facts
    val = source.get(basis) if isinstance(source, dict) else None
    return val if type(val) in (int, float) and math.isfinite(val) else None


def _assume_unreported(facts, basis):
    """Copy of facts with unreported claims filled in in the stock's favour, plus what was assumed.

    None of these figures is proven, so each one blocks trading. Most of them raise the upside."""
    facts, assumed = dict(facts), []
    if basis in ("ebitda", "revenue"):
        cash = facts.get("cash")
        if facts.get("excess_cash") is None and type(cash) in (int, float) and math.isfinite(cash):
            facts["excess_cash"] = cash + (facts.get("investments") or 0)
            assumed.append("excess cash (all cash and short-term investments)")
            if facts.get("investments") is None:
                assumed.append("short-term investments")
        for key, label in (("preferred", "preferred stock"), ("minority", "minority interests")):
            if facts.get(key) is None:
                facts[key] = 0
                assumed.append(label)
    if basis in ("common_earnings", "ebitda", "revenue") and facts.get("diluted_shares") is None:
        sources = facts.get("sources")
        yahoo = sources.get("Yahoo Finance") if isinstance(sources, dict) else None
        count = yahoo.get("diluted_shares") if isinstance(yahoo, dict) else None
        if type(count) in (int, float) and math.isfinite(count) and count > 0:
            facts["diluted_shares"] = count
            assumed.append("diluted share count (Yahoo's figure, not reconciled)")
        elif facts.get("shares") is not None:
            facts["diluted_shares"] = facts["shares"]
            assumed.append("diluted share count (ordinary shares used)")
    return facts, assumed


_PEER_KEYS = {"forward_pe": ("forward_pe", None), "ev_ebitda": ("ev_ebitda", None),
              "price_tangible_book": ("price_book", "book_per_share")}


def peer_position(method, multiple, facts, base_target):
    """Where the manager's base multiple sits against similar companies. A position only."""
    try:
        if method not in _PEER_KEYS:
            return None
        key, _ = _PEER_KEYS[method]
        if method == "price_tangible_book":
            # Yahoo has no tangible book for peers, so both sides use plain price to book.
            multiple = float(base_target) / float(facts["book_per_share"])
        spread = facts["peers"][key]
        low, high, n = float(spread["low"]), float(spread["high"]), spread["n"]
        multiple = float(multiple)
        if not all(math.isfinite(x) for x in (multiple, low, high)) or multiple <= 0:
            return None
        position = "above" if multiple > high else "below" if multiple < low else "inside"
        return {"position": position, "multiple": multiple, "low": low, "high": high, "n": n}
    except Exception:  # noqa: BLE001 - peers never make a valuation unavailable
        return None


def value(model, facts, asset_type="stock"):
    """Scenario upside from the manager's model. Never raises and never checks proof."""
    try:
        if not isinstance(facts, dict):
            raise ValueError("No supported company valuation method")
        frame = select(facts)
        if not frame or asset_type != "stock":
            raise ValueError("No supported company valuation method")
        if not isinstance(model, dict) or not model:
            raise ValueError("Structured scenarios unavailable")
        if model.get("method") != frame["method"]:
            raise ValueError("Selected method overridden without independent review")
        currency = facts.get("currency")
        if (not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha()
                or currency != model.get("currency")):
            raise ValueError("Missing or inconsistent quote currency")
        if model.get("horizon_months") != 12:
            raise ValueError("Pilot requires a 12-month forecast")
        basis = model.get("basis")
        if basis != "forward_eps" and SPLIT_REASON in (facts.get("reasons") or []):
            raise ValueError("A share split after the reporting period leaves the balance sheet "
                             "and share count on the old share basis")
        adjusted, assumed = _assume_unreported(facts, basis)
        out = calculate(model, adjusted)
        near = abs(out["targets"]["base"] - float(facts["price"])) <= 0.03 * float(facts["price"])
        peer = peer_position(frame["method"], model["base"].get("multiple"), facts, out["targets"]["base"])
        return {"available": True, "method": frame["method"], "basis": basis, **out,
                "near_price": near, "assumed": assumed, "peer": peer}
    except Exception as exc:  # the decision must survive any malformed model output
        if isinstance(exc, ValueError):
            reason = str(exc)
        elif isinstance(exc, (ArithmeticError, TypeError, KeyError, AttributeError)):
            reason = "Incomplete valuation inputs"
        else:
            logger.exception("Valuation failed")
            reason = f"Valuation failed ({type(exc).__name__})"
        return {"available": False, "unchecked_reason": reason}


def independent_value(profile, inputs, facts):
    """Calculate a separate per-share estimate at the target date.

    Use only dated review inputs. FCFE and residual income are per share for
    successive years *after* the target date. No terminal value is inferred
    from the manager's own model.
    """
    def read(field):
        return number(inputs.get(field), field)

    if profile in ("industrial", "profitable_growth", "bank"):
        bank = profile == "bank"
        discount, growth = read("discount_rate"), read("terminal_growth")
        if not (discount > 0 and -1 < growth < discount):
            raise ValueError("Invalid independent discount and growth rates")
        flows = inputs["residual_income_per_share" if bank else "fcfe_per_share"]
        if not isinstance(flows, list) or not 1 <= len(flows) <= 30:
            raise ValueError("Expected 1–30 annual cash flows")
        values = [number(x, "review cash flow") for x in flows]
        result = sum(v / (1 + discount) ** t for t, v in enumerate(values, 1))
        result += values[-1] * (1 + growth) / (discount - growth) / (1 + discount) ** len(values)
        if bank:
            result += read("book_per_share")
    elif profile == "reit":
        if read("liabilities") < 0 or read("other_claims") < 0:
            raise ValueError("Negative claims")
        result = (read("asset_value") - read("liabilities") - read("other_claims")) / number(
            facts.get("diluted_shares"), "diluted shares", positive=True)
    elif profile == "cyclical":
        result = target("ev_ebitda", "ebitda", {
            "metric": read("midcycle_ebitda"), "multiple": read("ev_ebitda")}, facts)
    elif profile == "dividend":
        result = read("fcf_per_share") / number(inputs.get("fcf_yield"), "FCF yield", positive=True)
    elif profile == "unprofitable_growth":
        margin = read("net_margin")
        if not 0 < margin <= 1 or read("revenue") <= 0:
            raise ValueError("Invalid path to profitability")
        result = target("forward_pe", "common_earnings", {
            "metric": read("revenue") * margin, "multiple": read("pe")}, facts)
    else:
        raise ValueError("Unsupported independent valuation")
    return float(number(result, "independent value", positive=True))
