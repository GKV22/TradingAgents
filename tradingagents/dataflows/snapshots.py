"""Cross-run dated data. Only vendor requests live here."""
import json
import os
from datetime import date
from pathlib import Path
from threading import Lock

from .utils import safe_ticker_component
from .valuation import positive
from tradingagents.audit import atomic

_lock = Lock()


def macro(day, cache):
    from .fred import _request
    day = date.fromisoformat(day).isoformat()
    path = Path(cache) / "macro" / (day+".json")
    with _lock:
        if path.exists():
            return json.loads(path.read_text(encoding="utf8"))
        if not os.getenv("FRED_API_KEY"):
            return {"gap":"FRED not configured"}
        result = {}
        for key in ("DFEDTARL","DFEDTARU","DGS10","UNRATE","CPIAUCSL"):
            try:
                observations = _request("series/observations", dict(
                    series_id=key, realtime_start=day, realtime_end=day, observation_end=day,
                    sort_order="desc", limit=12))["observations"]
                points = [(x["date"], float(x["value"])) for x in observations if x["value"] != "."]
                result[key] = dict(date=points[0][0], value=points[0][1],
                                   change=round(points[0][1]-points[1][1],6))
            except (ValueError, KeyError, IndexError, RuntimeError, OSError):
                result[key] = None
        if any(result.values()):
            atomic(path, result)
        return result


def prices(ticker, day):
    from .stockstats_utils import load_ohlcv
    safe_ticker_component(ticker)
    rows = load_ohlcv(ticker, date.fromisoformat(day).isoformat())
    return rows.sort_values("Date").drop_duplicates("Date", keep="last")


def performance_path(case, day):
    from tradingagents.outcomes import path_stats
    rows = prices(case["ticker"], day)
    dates = rows.Date.dt.strftime("%Y-%m-%d")
    first = rows[dates <= case["date"]].tail(1)
    if first.empty or (date.fromisoformat(case["date"])-first.Date.iloc[0].date()).days > 10:
        raise ValueError("Missing decision bar")
    rows = rows[rows.Date >= first.Date.iloc[0]]
    start, end = float(rows.Close.iloc[0]), float(rows.Close.iloc[-1])
    d = case.get("decision_data", {})
    targets = case.get("validation", {}).get("targets", {})
    # Rescale absolute levels to today's adjusted series before comparisons.
    base = case.get("decision_price")
    scale = start/base if positive(base) else None
    def adjusted(x):
        return x*scale if scale and positive(x) else None
    result = path_stats(rows, adjusted(d.get("stop")), adjusted(targets.get("base") or d.get("price_target")))
    if scale and targets and case.get("horizon_date") == day:
        result["inside_range"] = targets["bear"]*scale <= end <= targets["bull"]*scale
    return dict(result, decision_session=str(rows.Date.iloc[0].date()),
                review_session=str(rows.Date.iloc[-1].date()), start=start, end=end)


def dated_facts(builder, ticker, day, asset_type, cache, refresh=False):
    """Freeze a successful daily baseline. Explicit refresh creates a new baseline."""
    from hashlib import sha256
    safe_ticker_component(ticker)
    label = sha256(json.dumps([ticker,day,asset_type, day==date.today().isoformat()]).encode()).hexdigest()
    path = Path(cache)/"decision-facts-v1"/(label+".json")
    with _lock:
        if path.exists() and not refresh:
            data = json.loads(path.read_text(encoding="utf8"))
            return data["text"], data["facts"]
        facts = {}
        text = builder(ticker,day,asset_type,facts=facts)
        from tradingagents.audit import now
        facts["captured_at"] = now()
        if positive(facts.get("price")):
            atomic(path,dict(text=text,facts=facts))
            facts = json.loads(path.read_text(encoding="utf8"))["facts"]
        return text,facts


def filing_multiples(bars, observations):
    """Pair split-only adjusted closes with EPS restated to the same share basis."""
    import math
    series = []
    for filed, eps in observations:
        if not positive(eps):
            continue
        earlier = bars[bars.index.date <= filed]
        if earlier.empty or (filed-earlier.index[-1].date()).days > 7:
            continue
        split = math.prod(float(s) for s in bars.loc[bars.index.date > filed, "Stock Splits"] if s > 0)
        price = float(earlier.Close.iloc[-1])
        if positive(price):
            series.append(dict(filed=str(filed), pe=price*split/eps))
    return series


def five_year_pe(ticker_obj, snap, day):
    """Historical P/E sampled when periodic reports were filed, using original vintages."""
    from datetime import timedelta
    from .sec_edgar import _company_facts, _submissions, ttm_gaap_eps
    from .valuation import historical_range
    end = date.fromisoformat(day)
    start = end-timedelta(days=1826)
    raw = _company_facts(snap["cik"])
    recent = _submissions(snap["cik"])["filings"]["recent"]
    dates = sorted({date.fromisoformat(d) for d,t in zip(recent["filingDate"],recent["form"])
                    if t in ("10-Q","10-K") and str(start) <= d <= day})
    observations = [(d, (ttm_gaap_eps(raw,d) or {}).get("eps")) for d in dates]
    bars = ticker_obj.history(start=str(start),end=str(end+timedelta(days=1)),
                              auto_adjust=False,actions=True)
    points = filing_multiples(bars, observations)
    current = (snap.get("ttm_eps") or {}).get("eps")
    last = float(bars.Close.iloc[-1])
    return dict(points=points, **historical_range([p["pe"] for p in points],
                                                 last/current if positive(current) else None))
