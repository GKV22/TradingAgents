"""Outcome accounting for supervised research. Never submits or simulates orders."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import fmean

HORIZONS = (7, 30, 90, 180, 365)
US_SECTORS = {
    "technology": "XLK", "information technology": "XLK",
    "communication services": "XLC", "consumer cyclical": "XLY",
    "consumer discretionary": "XLY", "consumer defensive": "XLP",
    "consumer staples": "XLP", "energy": "XLE", "financial services": "XLF",
    "financials": "XLF", "healthcare": "XLV", "health care": "XLV",
    "industrials": "XLI", "basic materials": "XLB", "materials": "XLB",
    "real estate": "XLRE", "utilities": "XLU",
}


def benchmark_for(ticker, config=None):
    if config is None:
        from tradingagents.default_config import DEFAULT_CONFIG
        config = DEFAULT_CONFIG
    explicit = config.get("benchmark_ticker")
    if explicit:
        return explicit
    mapping = config.get("benchmark_map", {})
    for suffix, benchmark in mapping.items():
        if suffix and ticker.upper().endswith(suffix.upper()):
            return benchmark
    return mapping.get("", "SPY")


def sector_for(sector, benchmark):
    # Don't silently use US sectors for equities in other currencies.
    return US_SECTORS.get(str(sector).strip().lower()) if benchmark == "SPY" else None


def valid_price(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _pct(start, end):
    return round(100 * (end / start - 1), 6)


def _window(case, review, prices):
    """Use matched, completed sessions. No fills at a pre-decision close."""
    day = date.fromisoformat(case["date"])
    until = date.fromisoformat(review)
    stock, market = prices[case["ticker"]], prices[case["benchmark"]]
    sessions = sorted(d for d in stock.keys() & market.keys()
                      if day < d <= until and valid_price(stock[d]) and valid_price(market[d]))
    observed = {d for d in stock.keys() | market.keys() if day < d <= until}
    if set(sessions) != observed:
        raise LookupError("unmatched stock or benchmark session")
    if len(sessions) < 2 or (sessions[0] - day).days > 4 or (until - sessions[-1]).days > 4:
        raise LookupError("missing matched entry or review session")
    if any((b - a).days > 5 for a, b in zip(sessions, sessions[1:], strict=False)):
        raise LookupError("gap in common trading sessions")
    start, end = sessions[0], sessions[-1]
    reference = max((d for d in stock if 0 <= (day - d).days <= 4 and valid_price(stock[d])),
                    default=None)
    ret = _pct(stock[start], stock[end])
    bench = _pct(market[start], market[end])
    result = {
        "decision_close": stock.get(reference),
        "decision_close_date": reference.isoformat() if reference else None,
        "entry_close": stock[start], "entry_close_date": start.isoformat(),
        "review_close": stock[end], "review_close_date": end.isoformat(),
        "return_pct": ret, "benchmark": case["benchmark"],
        "benchmark_return_pct": bench, "excess_return_pct": round(ret - bench, 6),
        "sector_benchmark": case.get("sector_benchmark"),
        "sector_return_pct": None, "sector_excess_pct": None,
        "sessions": len(sessions), "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    sector = prices.get(case.get("sector_benchmark"), {})
    if valid_price(sector.get(start)) and valid_price(sector.get(end)):
        result["sector_return_pct"] = _pct(sector[start], sector[end])
        result["sector_excess_pct"] = round(ret - result["sector_return_pct"], 6)
    ctx = case["context"]
    # A Sell means avoid or exit, not permission to model a short. A
    # conditional recommendation without a verified fill is not an entry.
    long = case["eligible"] and case["rating"] in ("Buy", "Overweight", "Strong Buy")
    cost = ctx.get("cost_bps")
    result["net_return_pct"] = result["net_excess_pct"] = None
    # Simulate only an explicit next-close mandate. Never infer a fill
    # from a manager price, a threshold touched later or an unmet trigger.
    can_model = (ctx.get("fill_convention") == "next_matched_close"
                 and ctx.get("entry_price") is None and not ctx.get("entry_trigger"))
    if long and can_model and type(cost) in (int, float) and (cost == 0 or valid_price(cost)):
        result["net_return_pct"] = round(ret - cost / 100, 6)
        result["net_excess_pct"] = round(result["net_return_pct"] - bench, 6)
    # Only compare levels expressed on the same adjusted basis. These are
    # close observations, never assumptions about intraday stop execution.
    high, dd = stock[start], 0.0
    for d in sorted(d for d in stock if start <= d <= end):
        current = stock[d]
        if not valid_price(current):
            raise LookupError("invalid close")
        high = max(current, high)
        dd = min(dd, _pct(high, current))
        if ctx.get("level_basis") == "adjusted_close":
            for key, sign in (("target", 1), ("stop", -1)):
                level = ctx.get(key)
                if valid_price(level) and sign * (current - level) >= 0:
                    result.setdefault(key + "_date", d.isoformat())
    result["drawdown_pct"] = dd
    return result


def _group(rows):
    def mean(name):
        values = [out[name] for out, _ in rows if out.get(name) is not None]
        return round(fmean(values), 4) if values else None

    # Evaluate only directional calls relative to the benchmark. Neutral
    # observations contribute to coverage and returns but have no hit label.
    signs = {"Buy": 1, "Overweight": 1, "Strong Buy": 1, "Sell": -1, "Underweight": -1}
    hits = [signs[r] * o["excess_return_pct"] > 0 for o, r in rows if r in signs]
    return {
        "n": len(rows), "directional_n": len(hits),
        "hit_rate_pct": round(fmean(hits) * 100, 2) if hits else None,
        "position_n": sum(o.get("net_return_pct") is not None for o, _ in rows),
        **{k: mean(k) for k in ("return_pct", "excess_return_pct", "net_return_pct",
                               "net_excess_pct", "drawdown_pct", "sector_excess_pct")},
    }


def _method_checked(sample, days):
    """Ratings the method set on runs that stayed blocked, scored apart from eligible ones."""
    firsts = {}
    for case in sorted((c for c in sample if not c["eligible"]
                        and c["context"].get("rating_basis") == "method"),
                       key=lambda c: c["created_at"]):
        firsts.setdefault((case["ticker"].upper(), case["date"]), case)
    rows = []
    for case in firsts.values():
        due = date.fromisoformat(case["date"]) + timedelta(days=days)
        out = case["outcomes"].get(due.isoformat())
        if out:
            rows.append((out, case["rating"]))
    by_rating = defaultdict(list)
    for row in rows:
        by_rating[str(row[1] or "unknown")].append(row)
    return {"total": len(firsts), "scored": len(rows), "overall": _group(rows),
            "by_rating": {k: _group(v) for k, v in by_rating.items()}}


def summarize(cases, days=30, mode=""):
    mode = mode or "prospective"
    if days not in HORIZONS or mode not in ("historical", "prospective"):
        raise ValueError("unsupported horizon or analysis mode")
    sample = [c for c in cases if c["mode"] == mode]
    eligible = [c for c in sample if c["eligible"]]
    first = [c for c in eligible if c["primary"]]
    groups = {name: defaultdict(list) for name in
              ("rating", "sector", "industry", "model", "confidence", "method", "agent", "baseline")}
    scores = []
    for case in first:
        due = date.fromisoformat(case["date"]) + timedelta(days=days)
        out = case["outcomes"].get(due.isoformat())
        if not out:
            continue
        ctx = case["context"]
        row = (out, case["rating"])
        scores.append(row)
        for name in ("rating", "sector", "industry", "model", "confidence", "method"):
            label = case["rating"] if name == "rating" else ctx.get(name)
            groups[name][str(label or "unknown")].append(row)
        # Attribution is descriptive, never evidence that the agent caused
        # the result. Only explicit ratings on these same inputs qualify.
        for group, key in (("agent", "agent_ratings"), ("baseline", "baseline_ratings")):
            ratings = ctx.get(key)
            if isinstance(ratings, dict):
                for name, value in ratings.items():
                    if isinstance(value, str):
                        groups[group][name].append((dict(out, net_return_pct=None, net_excess_pct=None), value))
    return {
        "days": days, "mode": mode, "total": len(sample), "eligible": len(first),
        "repeats": len(eligible) - len(first), "scored": len(scores),
        "blocked": len(sample) - len(eligible),
        "coverage_pct": round(100 * len(scores) / len(sample), 2) if sample else None,
        "overall": _group(scores),
        "method_checked": _method_checked(sample, days),
        **{"by_" + name: {k: _group(rows) for k, rows in grouped.items()}
           for name, grouped in groups.items()},
    }


def load_closes(symbol, cutoff):
    from tradingagents.dataflows.stockstats_utils import load_ohlcv
    rows = load_ohlcv(symbol, cutoff.isoformat())
    return {date.fromisoformat(str(day)[:10]): float(price)
            for day, price in zip(rows["Date"], rows["Close"], strict=False)}


def lookup_closes(close_fn, symbol, start, cutoff):
    """Adapter for testing with single-session lookups instead of dataframes."""
    result = {}
    day = start - timedelta(days=4)
    while day <= cutoff:
        pair = close_fn(symbol, day.isoformat())
        if pair:
            price, session = pair
            session = date.fromisoformat(session)
            if session > day:
                raise LookupError("future price returned")
            result[session] = price
        day += timedelta(days=1)
    return result
