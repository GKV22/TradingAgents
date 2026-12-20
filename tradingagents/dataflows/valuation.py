"""Company valuation methods and scenario math. Monetary aggregates use whole currency units."""
from __future__ import annotations

import math
from decimal import Decimal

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


def select(facts):
    """Rank business models before the manager supplies scenario assumptions."""
    metrics = facts.get("metrics") or {}
    sector = str(facts.get("sector") or "").lower()
    industry = str(facts.get("industry") or "").lower()
    sic = str(facts.get("sic") or "")[:3]
    profile = facts.get("business_profile")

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
        elif sector in ("financial services", "financials", "real estate"):
            return {}
        elif "industrial" in sector and positive("ebitda"):
            profile = "industrial"
        elif positive("eps"):
            profile = "profitable_growth"
        elif (positive("revenue") and type(metrics.get("earnings")) in (int, float)
              and metrics["earnings"] < 0):
            profile = "unprofitable_growth"
        elif positive("dividend_per_share"):
            profile = "dividend"
    if not isinstance(profile, str) or profile not in PROFILES:
        return {}
    method, cross_check = PROFILES[profile]
    return {"profile": profile, "method": method, "bases": list(BASES[method]),
                "cross_check": cross_check, "sector": sector, "industry": industry}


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
