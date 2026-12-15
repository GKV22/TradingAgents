"""Descriptive performance. Never treat multiple runs as independent investments."""
from collections import defaultdict
from datetime import date
from statistics import mean

from tradingagents.dataflows.valuation import positive


def benchmark_for(ticker, config):
    table = config.get("benchmark_map", {})
    return config.get("benchmark_ticker") or next(
        (v for k,v in table.items() if k and ticker.upper().endswith(k.upper())),
        table.get("", "SPY"))


def path_stats(rows, stop=None, target=None):
    if len(rows) < 2:
        return {}
    closes = rows["Close"]
    if not all(positive(float(c)) for c in closes):
        raise ValueError("Invalid price path")
    after = rows.iloc[1:]
    return dict(drawdown_pct=round(100*(closes/closes.cummax()-1).min(), 2),
                stop_hit=bool(after["Low"].min() <= stop) if positive(stop) else None,
                target_hit=bool(after["High"].max() >= target) if positive(target) else None)


def scoreboard(cases, days=30, mode=None):
    cases = [c for c in cases if not mode or c.get("mode","legacy") == mode]
    cases.sort(key=lambda c: (c.get("created_at",""), c.get("case_id","")))
    seen, observations = set(), []
    for c in cases:
        key = (c["ticker"].upper(), c["date"])
        if key in seen:
            continue
        seen.add(key)
        for day, o in c.get("outcomes", {}).items():
            if (date.fromisoformat(day)-date.fromisoformat(c["date"])).days == days:
                observations.append((c,o))
    def group(fn):
        groups = defaultdict(list)
        for case, outcome in observations:
            for key in fn(case):
                groups[str(key or "Unknown")].append(outcome)
        result = []
        for key, items in sorted(groups.items()):
            excess = [o["excess_return_pct"] for o in items]
            inside = [int(o["inside_range"]) for o in items if o.get("inside_range") is not None]
            result.append(dict(label=key,n=len(items),mean_return=round(mean(o["return_pct"] for o in items),2),
                               mean_excess=round(mean(excess),2),beat_pct=round(mean(x>0 for x in excess)*100,1),
                               coverage_pct=round(mean(inside)*100,1) if inside else None))
        return result
    return dict(runs=len(cases), opportunities=len(seen), scored=len(observations), days=days,
                by_rating=group(lambda c:[c.get("original_action")]),
                by_confidence=group(lambda c:[c.get("decision_data",{}).get("confidence")]),
                by_verdict=group(lambda c:[c.get("verdict")]),
                by_mode=group(lambda c:[c.get("mode","legacy")]),
                by_policy=group(lambda c:sorted(set(c.get("policy_ids",[])))))
