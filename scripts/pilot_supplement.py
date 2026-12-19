"""Build a separate financial supplement from the local cache. Never refresh or overwrite the pilot."""

import argparse
import json
from datetime import date
from pathlib import Path

from scripts.replay_twenty import DAY, MANIFEST, digest
from tradingagents.dataflows import financial_measures as fm


def supplement(data, day, bank):
    frozen = fm.freeze(data, day)
    annual = fm.annual_ifrs(data, day)
    dates = [
        date.fromisoformat(r["end"])
        for tag in frozen["facts"]["us-gaap"].values()
        for rows in tag["units"].values()
        for r in rows
        if r.get("start")
    ]
    end = max(dates, default=None)
    panel = fm.evidence_panel(frozen, day, end, financial=bank)
    panel.update(annual_ifrs=annual, as_of=day.isoformat(), usable=bool(panel["values"]))
    if not panel["values"]:
        panel["summary"] = "No fresh aligned trailing measures. Independent review required."
    panel["accessions"] = sorted(
        {
            row["accn"]
            for tag in frozen["facts"]["us-gaap"].values()
            for rows in tag["units"].values()
            for row in rows
            if row.get("accn")
        }
    )
    return panel


def build(cache):
    companies = json.loads(MANIFEST.read_text())["companies"]
    result = {}
    for ticker, info in companies.items():
        cik = int(info["cik"])
        path = cache / f"facts_{cik}.json"
        try:
            raw = path.read_bytes()
            data = json.loads(raw)
            if int(data["cik"]) != cik:
                raise ValueError("issuer mismatch")
            panel = supplement(data, DAY, ticker in {"JPM", "BAC", "WFC"})
            panel.update(cik=cik, hash=digest(raw), same_snapshot=digest(raw) == info["sha256"])
            result[ticker] = panel
        except (OSError, ValueError, TypeError, KeyError) as err:
            result[ticker] = {"usable": False, "error": type(err).__name__}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    print(json.dumps(build(parser.parse_args().cache), allow_nan=False, indent=2))
