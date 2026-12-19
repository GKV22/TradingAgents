"""Rebuild the fact sheet offline from recorded real data, one company of each
kind, and check what must always hold.

Fixtures are recorded with:
    python -m scripts.factsheet_sweep --date 2026-12-14 --record tests/fixtures/fact_sheets TICKER ...
They hold the SEC responses the build read (trimmed), the vendor's tables and
prices. A failure here means a code change broke a real company's sheet.
"""

import gzip
import json
from pathlib import Path

import pandas as pd
import pytest
import requests

import tradingagents.dataflows.fact_sheet as fs
from scripts.factsheet_sweep import check_fact_sheet

FIXTURES = Path(__file__).parent / "fixtures" / "fact_sheets"

# What each kind of company must show (in the sheet) or report (in its gaps).
EXPECT = {
    "MSFT": {"body": ["TTM revenue", "free cash flow", "**net cash"]},
    "PEP": {"body": ["TTM revenue", "Market cap at decision price"]},       # 12/16-week quarters
    "BRK-B": {"gaps": ["does not match the"], "absent": ["Market cap at decision price"]},
    "TSM": {"gaps": ["reported in TWD"], "absent": ["Market cap at decision price"]},
    "JPM": {"body": ["Market cap at decision price"], "gaps": ["not meaningful"],
            "absent": ["**net cash", "enterprise value"]},
    "O": {"body": ["TTM revenue", "**net debt"]},                           # REIT
    "SBUX": {"body": ["**net debt", "Lease obligations"]},                 # negative equity
    "CRWV": {"body": ["TTM revenue", "200-day SMA"]},                       # recent listing
    "SPY": {"gaps": ["no SEC company financial data", "no quarterly balance sheet"]},
    "GCT": {"body": ["Lease obligations", "TTM revenue"]},
    "ADBE": {"body": ["Financial Targets"]},
    "KLAC": {"body": ["Fiscal year ends **June 30**", "TTM revenue"]},
}


def _load(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def _frame(table: dict | None) -> pd.DataFrame | None:
    if not table:
        return None
    return pd.DataFrame(table["data"], index=table["index"],
                        columns=pd.to_datetime(table["columns"])).astype(float)


class _RecordedTicker:
    def __init__(self, fixture: dict):
        self.info = fixture["info"]
        self.quarterly_balance_sheet = _frame(fixture["balance_sheet"]) if fixture["balance_sheet"] \
            else pd.DataFrame()
        self.quarterly_income_stmt = _frame(fixture["income_stmt"])


def _replay(monkeypatch, tmp_path, fixture: dict) -> str:
    sec = fixture["sec"]
    monkeypatch.setattr(fs, "_vendor_available", lambda d: d.isoformat() == fixture["trade_date"])

    def fetch(url):
        if url not in sec:
            raise LookupError(f"not recorded: {url}")
        if isinstance(sec[url], int):           # the SEC answered with an error status
            resp = requests.Response()
            resp.status_code = sec[url]
            raise requests.HTTPError(f"{sec[url]} (recorded)", response=resp)
        return sec[url].encode("utf-8", "surrogateescape")

    monkeypatch.setattr(fs.sec_edgar, "_fetch", fetch)
    monkeypatch.setattr(fs.sec_edgar, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(fs.yf, "Ticker", lambda symbol: _RecordedTicker(fixture))
    monkeypatch.setattr(fs, "yf_retry", lambda fn: fn())
    monkeypatch.setattr(fs, "_LIVE_WINDOW_DAYS", -1)          # historical: no as-of-today feeds
    prices = fixture["prices"]
    if prices:
        rows = pd.DataFrame(prices["data"], columns=prices["columns"])
        rows["Date"] = pd.to_datetime(rows["Date"])
        monkeypatch.setattr(fs, "_verified_rows", lambda symbol, day: rows)
    return fs.build_fact_sheet(fixture["ticker"], fixture["trade_date"])


@pytest.mark.parametrize("ticker", sorted(EXPECT))
def test_recorded_company_sheet_holds(ticker, monkeypatch, tmp_path):
    fixture = _load(FIXTURES / f"{ticker}.json.gz")
    text = _replay(monkeypatch, tmp_path, fixture)
    assert check_fact_sheet(text, fixture["trade_date"], fixture["info"]) == []

    body, _, gaps = text.partition("### Data gaps")
    want = EXPECT[ticker]
    for phrase in want.get("body", []):
        assert phrase in body, f"{ticker}: expected {phrase!r} in the sheet"
    for phrase in want.get("gaps", []):
        assert phrase in gaps, f"{ticker}: expected {phrase!r} in the data gaps"
    for phrase in want.get("absent", []):
        assert phrase not in body, f"{ticker}: {phrase!r} should not be in the sheet"


def test_every_fixture_has_expectations():
    recorded = {p.name.removesuffix(".json.gz") for p in FIXTURES.glob("*.json.gz")}
    assert recorded == set(EXPECT)
