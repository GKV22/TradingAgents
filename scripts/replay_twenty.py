"""Reproduce the dated diagnostic for the pilot universe, without any model or trade."""

import argparse
import json
from datetime import date
from hashlib import sha256
from math import isfinite
from pathlib import Path
from statistics import fmean

from scripts.validate_pilot import SECTORS, prices
from tradingagents.dataflows import sec_edgar as sec
from tradingagents.outcomes import _window

DAY = date(2026, 11, 16)
WINDOWS = {7: "2026-11-23", 30: "2026-12-16"}
MANIFEST = Path(__file__).resolve().parents[1] / "docs" / "pilot-control-results.json"


def digest(data):
    return sha256(data).hexdigest()


def evidence(symbol, raw, stock, market):
    observed = {d for d in market if d <= DAY}
    if observed != {d for d in stock if d <= DAY} or DAY not in observed or len(observed) < 20:
        raise ValueError("Incomplete observation history")
    days = sorted(observed)[-20:]
    if not all(isfinite(stock[d]) and stock[d] > 0 for d in days):
        raise ValueError("Invalid price")
    mean = fmean(stock[d] for d in days)
    packet = {
        "ticker": symbol,
        "day": DAY.isoformat(),
        "close": stock[DAY],
        "sma20": mean,
        "distance": 100 * (stock[DAY] / mean - 1),
        "screen": "above" if stock[DAY] > mean else "below_or_equal",
    }
    for label, concepts in (
        ("earnings", sec.NET_INCOME_CONCEPTS),
        ("revenue", sec.REVENUE_CONCEPTS),
        ("ocf", sec.OCF_CONCEPTS),
    ):
        value = sec.ttm_flow(raw, concepts, DAY)
        if value:
            packet[label] = {
                "end": value["end"].isoformat(),
                "usd": value["value"],
                "age_days": (DAY - value["end"]).days,
            }
    return packet


def replay(root):
    index = json.loads(MANIFEST.read_text())["companies"]
    result = {}
    for sector, group in SECTORS.items():
        for ticker in group.split():
            info = index[ticker]
            raw = (root / "co" / f"{ticker}.json").read_bytes()
            if digest(raw) != info["sha256"] or int(json.loads(raw)["cik"]) != int(info["cik"]):
                raise ValueError(f"SEC snapshot changed for {ticker}")
            history = {}
            for key in (ticker, "SPY", sector):
                path = root / "prices" / key.lower()
                if digest(path.read_bytes()) != info["price_digest"][key]:
                    raise ValueError(f"Price snapshot changed for {key}")
                history[key] = prices(path)
            runs = []
            for _ in range(3):
                inputs = evidence(ticker, json.loads(raw), history[ticker], history["SPY"])
                runs.append(digest(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()))
            if len(set(runs)) != 1 or inputs["screen"] != info["screen"]:
                raise ValueError(f"Control comparison failed for {ticker}")
            case = {
                "ticker": ticker,
                "benchmark": "SPY",
                "sector_benchmark": sector,
                "date": DAY.isoformat(),
                "eligible": False,
                "context": {},
            }
            outcomes = {}
            for length, end in WINDOWS.items():
                out = _window(case, end, history)
                if out["entry_close_date"] != "2026-11-17" or out["review_close_date"] != end:
                    raise ValueError("Unexpected observation dates")
                outcomes[length] = {
                    k: out[k]
                    for k in (
                        "return_pct",
                        "excess_return_pct",
                        "sector_excess_pct",
                        "drawdown_pct",
                    )
                }
            result[ticker] = {
                "evidence": inputs,
                "hashes": runs,
                "sector": sector,
                "outcomes": outcomes,
            }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(replay(parser.parse_args().root), indent=2, allow_nan=False))
