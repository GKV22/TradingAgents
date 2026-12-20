"""Offline controls on frozen SEC companyfacts and Stock Analysis history pages.

Pass the snapshot root with co/TICKER.json and prices/lowercase-ticker files.
Print aggregate checks. Never call a model, write to the ledger or place orders.
"""
import argparse
import json
from collections import Counter
from datetime import date, datetime
from hashlib import sha256
from math import isclose
from pathlib import Path

from bs4 import BeautifulSoup

from tradingagents.dataflows import sec_edgar as sec
from tradingagents.outcomes import _window

SECTORS = {"XLK": "MSFT NVDA AMD TSM PLTR CRWD ZS CRWV", "XLC": "GOOGL MNTN",
           "XLY": "AMZN", "XLF": "JPM BAC WFC", "XLRE": "O PLD", "XLE": "XOM CVX",
           "XLP": "WMT COST"}
CUTOFF = date(2026, 12, 18)


def annual(data):
    """Compare annual USD disclosures with four quarters available on filing day."""
    tags = data["facts"].get("us-gaap", {})
    if not tags:
        return {"status": "unsupported taxonomy"}
    results = {}
    for label, concepts in (("income", sec.NET_INCOME_CONCEPTS), ("revenue", sec.REVENUE_CONCEPTS),
                            ("cash_flow", sec.OCF_CONCEPTS), ("capex", sec.CAPEX_CONCEPTS)):
        rows = [(tag, r) for tag in concepts for r in tags.get(tag, {}).get("units", {}).get("USD", [])
                if r.get("form") == "10-K" and r.get("start") and r["filed"] <= CUTOFF.isoformat()
                and 364 <= (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days + 1 <= 371]
        if not rows:
            continue
        tag, row = max(rows, key=lambda item: (item[1]["end"], item[1]["filed"]))
        if label != "income" and row["end"] != results.get("income", {}).get("end"):
            continue
        filed = date.fromisoformat(row["filed"])
        if (CUTOFF - filed).days > 460:
            continue
        runs = [sec.ttm_flow(data, (tag,), filed) for _ in range(3)]
        calc = runs[0]
        status = "unavailable"
        if calc and calc["end"].isoformat() == row["end"]:
            status = "match" if isclose(calc["value"], row["val"], rel_tol=0, abs_tol=1) else "exception"
        results[label] = {"end": row["end"], "filed": row["filed"], "accession": row["accn"],
                          "tag": tag, "status": status, "repeatable": runs[0] == runs[1] == runs[2]}
    if not results:
        return {"status": "no comparable annual filing"}
    return results


def prices(path):
    page = BeautifulSoup(path.read_bytes(), "html.parser")
    result = {}
    for row in page.select("tbody tr"):
        cells = [c.get_text(strip=True) for c in row.select("td")]
        if len(cells) < 6:
            continue
        d = datetime.strptime(cells[0], "%b %d, %Y").date()
        if d in result:
            raise ValueError("duplicate session")
        if d <= CUTOFF:
            result[d] = float(cells[5].replace(",", ""))
    return result


def run(root):
    summary, counts = {}, Counter()
    for sector, names in SECTORS.items():
        for symbol in names.split():
            raw = (root / "co" / (symbol + ".json")).read_bytes()
            data = json.loads(raw)
            check = annual(data)
            result = {"cik": data["cik"], "sha256": sha256(raw).hexdigest(), "checks": check}
            summary[symbol] = result
            for label, value in check.items():
                if isinstance(value, dict):
                    counts[label + "_" + value["status"]] += 1
                    counts["unstable"] += int(not value["repeatable"])
            history = {s: prices(root / "prices" / s.lower()) for s in (symbol, "SPY", sector)}
            result["sessions"] = len(history[symbol])
            # A diagnostic baseline using only information through the decision close.
            cutoff = date(2026, 11, 16)
            dates = sorted(d for d in history[symbol] if d <= cutoff)[-20:]
            if len(dates) != 20 or dates[-1] != cutoff:
                raise ValueError("incomplete baseline window")
            above = history[symbol][cutoff] > sum(history[symbol][d] for d in dates) / 20
            result["screen"] = "above" if above else "below_or_equal"
            result["price_digest"] = {s: sha256((root / "prices" / s.lower()).read_bytes()).hexdigest()
                                      for s in history}
            for days in (7, 30):
                case = {"ticker": symbol, "date": "2026-11-16", "benchmark": "SPY",
                        "sector_benchmark": sector, "eligible": False, "context": {}}
                until = "2026-11-23" if days == 7 else "2026-12-16"
                try:
                    w = _window(case, until, history)
                    if w["entry_close_date"] != "2026-11-17" or w["review_close_date"] != until:
                        raise LookupError
                    if w["sector_return_pct"] is None or w["net_return_pct"] is not None:
                        raise LookupError
                    counts[f"matched_{days}"] += 1
                    counts[f"screen_{days}_direction_matches"] += int(
                        (1 if above else -1) * w["excess_return_pct"] > 0)
                except LookupError:
                    counts[f"missing_{days}"] += 1
    return {"controls": counts, "companies": summary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    print(json.dumps(run(parser.parse_args().snapshot), indent=2))
