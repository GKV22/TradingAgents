"""Auditable per-share inputs. Multiples apply only to the selected basis."""
import math
from datetime import date
from statistics import median


def positive(x):
    return isinstance(x, (float, int)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def fiscal_inputs(facts, day, mmdd):
    """Estimated fiscal labels. Do not roll an unreported fiscal year silently."""
    if not mmdd:
        return
    try:
        d = date.fromisoformat(day)
        end = date(d.year, int(mmdd[:2]), int(mmdd[2:]))
        if end < d:
            end = end.replace(year=end.year+1)
        prior = end.replace(year=end.year-1)
        labels = [end.replace(year=end.year+i).isoformat() for i in range(3)]
    except ValueError:
        return
    facts.update(year_fraction=(end-d).days/(end-prior).days, fiscal_ends_estimated=labels)


def frame(facts, config=None):
    cfg = config or {}
    f = dict(facts)
    price = f.get("price")
    f["horizon_months"] = int(cfg.get("decision_horizon_months", 12))
    f["hurdle_pct"] = float(cfg.get("return_hurdle_pct", 15))
    f["min_reward_risk"] = float(cfg.get("min_reward_risk", 2))
    a, b, c = (f.get(k) for k in ("eps_current","eps_next","eps_following"))
    w = f.get("year_fraction")
    if positive(a) and positive(b) and w is not None and 0 <= w <= 1:
        f["forward_eps"] = a*w + b*(1-w)
        if c is None:
            c = b
            f["assumption"] = "Third-year street EPS unavailable. Hold second-year EPS flat."
        if positive(c):
            f["next_forward_eps"] = b*w + c*(1-w)
    shares = f.get("shares")
    if positive(shares):
        for key in ("revenue","fcf","book"):
            if f.get(key) is not None:
                f[key+"_per_share"] = f[key]/shares
        if positive(price):
            f["market_cap"] = shares*price
            if f.get("fcf") is not None:
                f["fcf_yield_pct"] = 100*f["fcf"]/f["market_cap"]
    if f.get("ev") is not None and positive(f.get("revenue")):
        f["ev_revenue"] = f["ev"]/f["revenue"]
    if positive(price):
        for key in ("trailing_eps","eps_current","eps_next","forward_eps"):
            if positive(f.get(key)):
                f["pe_"+key] = price/f[key]
    preferred = {"bank":"book_per_share","reit":"affo_per_share",
                 "cyclical":"normalized_eps","cash_flow":"fcf_per_share",
                 "growth":"revenue_per_share"}.get(cfg.get("valuation_profile"))
    choices = [preferred] if preferred else ["forward_eps","trailing_eps","fcf_per_share","revenue_per_share"]
    metric = next((k for k in choices if positive(f.get(k))), None)
    f["basis"] = metric
    f["valuation_profile"] = cfg.get("valuation_profile","auto")
    f["basis_reason"] = ("Configured profile" if preferred else
                         "First positive available input in forward EPS, trailing EPS, FCF/share, sales/share order")
    if not metric:
        f["basis_reason"] = "No positive verified input for selected profile"
    if metric and positive(price):
        f["reference_multiple"] = price/f[metric]
        if metric == "forward_eps" and "next_forward_eps" in f and f["horizon_months"] == 12:
            f["base_value"] = f["reference_multiple"]*f["next_forward_eps"]
    return f


def historical_range(samples, current):
    """Summarize comparable positive multiples only."""
    values = [s for s in samples if positive(s)]
    if not values:
        return {}
    return dict(n=len(values), low=min(values), median=median(values), high=max(values),
                percentile=100*sum(v <= current for v in values)/len(values) if positive(current) else None)


def scenarios(f, rows):
    if len(rows) != 3 or {r["case"] for r in rows} != {"bear","base","bull"}:
        raise ValueError("Require bear, base and bull scenarios")
    if not positive(f.get("price")):
        raise ValueError("Decision price unavailable")
    if any(not math.isfinite(r["probability"]) or not 0 <= r["probability"] <= 100 for r in rows):
        raise ValueError("Invalid probability")
    if abs(sum(r["probability"] for r in rows)-100) > 1e-6:
        raise ValueError("Probabilities must total 100%")
    allowed = {f.get("basis")}
    if f.get("basis") == "forward_eps":
        allowed.add("next_forward_eps")
    if len({r["metric"] for r in rows}) != 1:
        raise ValueError("Scenarios must use one basis")
    targets = {}
    for r in rows:
        k = r["metric"]
        if k not in allowed or not positive(f.get(k)) or not positive(r["multiple"]):
            raise ValueError("Scenario basis or multiple unavailable")
        value = f[k]*r["multiple"]
        if not positive(value):
            raise ValueError("Invalid scenario price")
        targets[r["case"]] = value
    if not targets["bear"] <= targets["base"] <= targets["bull"]:
        raise ValueError("Scenario prices out of order")
    weighted = sum(targets[r["case"]]*(r["probability"]/100) for r in rows)
    p = f["price"]
    upside, loss = targets["bull"]-p, p-targets["bear"]
    rr = upside/loss if loss > 0 and upside >= 0 else None
    expected = 100*(weighted/p-1)
    return dict(targets=targets, weighted_value=weighted, expected_pct=expected,
                upside_pct=100*upside/p, downside_pct=-100*loss/p, reward_risk=rr,
                buy_test=rr is not None and rr >= f["min_reward_risk"] and expected >= f["hurdle_pct"])
