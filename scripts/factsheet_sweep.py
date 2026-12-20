"""Fact-sheet sweep: build the fact sheet for many kinds of company and check it.

No language-model calls. Uses the app's own data code (SEC EDGAR and the price
vendor), so what it sees is what a real run would see. Needs
SEC_EDGAR_USER_AGENT in the environment or .env.

    python -m scripts.factsheet_sweep                       # default list, today
    python -m scripts.factsheet_sweep --date 2026-12-14 MSFT PEP
    python -m scripts.factsheet_sweep --record tests/fixtures/fact_sheets MSFT PEP

Prints each sheet's problems (see ``check_fact_sheet``) and exits 1 if any.
``--record DIR`` also saves each ticker's inputs (trimmed SEC responses, vendor
tables and prices) so tests/test_fact_sheet_recorded.py can rebuild the sheet
offline. Sheets are written to ``--out`` (default: a folder in the system temp dir).
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import json
import re
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

# (ticker, kind): one or more of each kind of company the sheet must handle.
DEFAULT_TICKERS = [
    ("AAPL", "mega-cap, 52/53-week year"), ("MSFT", "mega-cap software, June year"),
    ("GOOGL", "dual class"), ("NVDA", "January year"),
    ("KLAC", "semis, June year"), ("LRCX", "semis, June year"), ("MU", "semis, August year"),
    ("CRM", "software, January year"), ("ADBE", "software, 'Financial Targets' outlook"),
    ("SNOW", "software, loss-making"), ("ZS", "software, July year"),
    ("JPM", "bank"), ("USB", "regional bank"), ("PGR", "insurer"),
    ("BRK-B", "conglomerate, two share classes"), ("V", "payments"),
    ("O", "REIT"), ("PLD", "REIT"),
    ("WMT", "retail, January year"), ("COST", "retail, 52/53-week year"),
    ("DG", "retail, leases"), ("MCD", "negative equity"), ("SBUX", "negative equity, leases"),
    ("DAL", "airline, leases"), ("XOM", "energy"), ("NEE", "utility"),
    ("LLY", "pharma"), ("MRNA", "biotech, loss-making"), ("CAT", "industrial"),
    ("PEP", "12/16-week quarters"), ("F", "autos, finance arm"),
    ("TSM", "foreign filer, TWD"), ("ASML", "foreign filer"), ("SHOP", "Canadian, US forms"),
    ("CRWV", "recent listing"), ("GCT", "marketplace, leases above debt"),
    ("SPY", "fund, not a company"),
]

_MONEY = r"(-?\$[\d,]+(?:\.\d+)?)M"


def _millions(text: str) -> float:
    return float(text.replace("$", "").replace(",", ""))


def _close(a: float, b: float, tol: float = 0.2) -> bool:
    """Equal to the rounding of figures printed to 0.1M (``tol`` in millions)."""
    return abs(a - b) <= tol + 1e-6 * max(abs(a), abs(b))


def check_fact_sheet(text: str, trade_date: str, vendor_info: dict | None = None) -> list[str]:
    """Problems with a rendered fact sheet; an empty list means it passed.

    Checks what must always hold, whatever the company: nothing dated after the
    trade date, the sheet's own arithmetic adds up, no step failed with an
    exception, and (given the vendor's summary figures for the same day) no
    unit, share-class or currency error in the market cap.
    """
    if not text.strip():
        return ["the fact sheet is empty"]
    problems: list[str] = []
    as_of = date.fromisoformat(trade_date)

    gaps = text.split("### Data gaps", 1)[1] if "### Data gaps" in text else ""
    for line in gaps.splitlines():
        if re.search(r"\(\w*(?:Error|Exception)\w*\)", line):
            problems.append(f"a step failed with an exception: {line[2:140]}")

    if "Decision price: **$" not in text:
        problems.append("no decision price")

    dated = (("decision close", r"close on (\d{4}-\d{2}-\d{2})"),
             ("periodic filing", r"Latest periodic filing.*?filed (\d{4}-\d{2}-\d{2})"),
             ("earnings release", r"^- Filed (\d{4}-\d{2}-\d{2}):"),
             ("quarter", r"^\| (\d{4}-\d{2}-\d{2}) \|"))
    for label, pattern in dated:
        for found in re.findall(pattern, text, re.M):
            if date.fromisoformat(found) > as_of:
                problems.append(f"{label} dated {found} is after the trade date (look-ahead)")

    m = re.search(rf"Cash {_MONEY} \+ short-term investments {_MONEY} − (?:borrowings|total debt) "
                  rf"{_MONEY} = \*\*net (cash|debt) {_MONEY}\*\*", text)
    net_cash = None
    if m:
        cash, sti, debt, kind, net = m.groups()
        net_cash = _millions(net) * (1 if kind == "cash" else -1)
        if not _close(_millions(cash) + _millions(sti) - _millions(debt), net_cash, 0.3):
            problems.append(f"net cash does not add up: {m.group(0)}")

    m = re.search(rf"Market cap at decision price: {_MONEY}(?:; enterprise value: {_MONEY})?", text)
    if m:
        mcap = _millions(m.group(1))
        ev = _millions(m.group(2)) if m.group(2) else None
        if ev is not None and net_cash is not None and not _close(mcap - net_cash, ev, 0.3):
            problems.append(f"enterprise value is not market cap minus net cash: {m.group(0)}")
        info = vendor_info or {}
        currency = str(info.get("financialCurrency") or "").upper()
        if vendor_info is not None and currency != "USD":
            problems.append("market cap shown although the vendor reports in "
                            f"{currency or 'an unstated currency'}")
        vendor_cap = info.get("marketCap")
        if vendor_cap and not 0.5 <= mcap * 1e6 / vendor_cap <= 2.0:
            problems.append(f"market cap {mcap:,.0f}M is far from the vendor's "
                            f"{vendor_cap / 1e6:,.0f}M (share class or unit error?)")

    revenue_table = text.split("| Quarter ended | Revenue |", 1)[1] if "| Quarter ended | Revenue |" in text else ""
    revenue_table = re.split(r"\n(?!\|)", revenue_table, maxsplit=1)[0]  # up to the table's end
    rows = re.findall(rf"^\| (\d{{4}}-\d{{2}}-\d{{2}}) \| {_MONEY} \|", revenue_table, re.M)
    m = re.search(rf"TTM revenue: {_MONEY}", text)
    if m and len(rows) >= 4:
        last4 = rows[-4:]
        if not _close(sum(_millions(v) for _, v in last4), _millions(m.group(1)), 0.5):
            problems.append("TTM revenue is not the sum of the four latest quarters in the table")
        span = (date.fromisoformat(last4[-1][0]) - date.fromisoformat(last4[0][0])).days
        if span > 290:
            problems.append(f"TTM revenue spans quarters {span} days apart (not consecutive)")

    m = re.search(rf"GAAP diluted EPS \(to [\d-]+\): (-?)\$([\d.]+) \(TTM GAAP net income "
                  rf"{_MONEY} ÷ ([\d,.]+)M diluted", text)
    if m:
        eps = float(m.group(2)) * (-1 if m.group(1) else 1)
        income, shares = _millions(m.group(3)), float(m.group(4).replace(",", ""))
        if shares < 1 or abs(income / shares - eps) > max(0.02, 0.02 * abs(eps)):
            problems.append(f"EPS does not match net income ÷ shares: {m.group(0)}")

    m = re.search(rf"free cash flow \(to [\d-]+\): \*\*{_MONEY}\*\* = operating cash flow "
                  rf"{_MONEY} − capital expenditure {_MONEY}", text)
    if m and not _close(_millions(m.group(2)) - _millions(m.group(3)), _millions(m.group(1)), 0.3):
        problems.append(f"free cash flow does not add up: {m.group(0)}")
    return problems


# ── Recording: inputs for offline tests ─────────────────────────────────────

def _plain(value):
    """JSON-safe copy (dates as text, numpy scalars as Python numbers)."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(_plain(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        with contextlib.suppress(TypeError, ValueError):
            value = value.item()
    if isinstance(value, float) and value != value:
        return None
    return value


def _table(df) -> dict | None:
    if df is None or getattr(df, "empty", True):
        return None
    return {"index": [str(i) for i in df.index],
            "columns": [c.isoformat() if hasattr(c, "isoformat") else str(c) for c in df.columns],
            "data": _plain(df.where(df.notna(), None).values.tolist())}


def _trim_sec(url: str, body: bytes, ticker: str, as_of: date, used: set) -> str:
    """Keep only what the fact sheet reads, so a fixture stays small."""
    if url.endswith("company_tickers.json"):
        table = json.loads(body)
        wanted = {ticker.upper(), ticker.upper().replace(".", "-")}
        rows = {k: r for k, r in table.items() if str(r.get("ticker", "")).upper() in wanted}
        return json.dumps(rows)
    if "/api/xbrl/companyfacts/" in url:
        facts = json.loads(body)
        since = (as_of - timedelta(days=5 * 366)).isoformat()
        gaap = facts.get("facts", {}).get("us-gaap", {})
        kept: dict = {}
        for concept, unit in used:
            entries = gaap.get(concept, {}).get("units", {}).get(unit)
            if entries is not None:
                kept.setdefault(concept, {"units": {}})["units"][unit] = [
                    e for e in entries if str(e.get("end", "")) >= since]
        return json.dumps({"cik": facts.get("cik"), "entityName": facts.get("entityName"),
                           "facts": {"us-gaap": kept}})
    if "/submissions/" in url:
        subs = json.loads(body)
        since = (as_of - timedelta(days=3 * 366)).isoformat()
        recent = subs.get("filings", {}).get("recent", {})
        forms = recent.get("form", [])
        keep = [i for i, d in enumerate(recent.get("filingDate", []))
                if d >= since and forms[i] in _FORMS_READ]
        subs["filings"] = {"recent": {k: [v[i] for i in keep] for k, v in recent.items()
                                      if isinstance(v, list)}}
        return json.dumps(subs)
    return body.decode("utf-8", "surrogateescape")


# The filing types the fact sheet reads from a company's filing index.
_FORMS_READ = {"10-Q", "10-K", "10-Q/A", "10-K/A", "8-K", "8-K/A", "20-F", "40-F", "6-K"}


def _write_fixture(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    tmp.replace(path)


# ── The sweep ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tickers", nargs="*", help="tickers (default: the built-in list)")
    parser.add_argument("--date", default=date.today().isoformat(), help="trade date YYYY-MM-DD")
    parser.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "factsheet_sweep"),
                        help="folder for the sheets")
    parser.add_argument("--record", metavar="DIR", help="also save inputs for offline tests")
    args = parser.parse_args(argv)

    repo = Path(__file__).resolve().parents[1]
    try:
        from dotenv import load_dotenv

        load_dotenv(repo / ".env")
    except ImportError:
        pass

    import requests

    import tradingagents.dataflows.fact_sheet as fs
    from tradingagents.dataflows import sec_edgar
    from tradingagents.dataflows.utils import safe_ticker_component

    kinds = dict(DEFAULT_TICKERS)
    tickers = [(t.upper(), kinds.get(t.upper(), "ad hoc")) for t in args.tickers] or DEFAULT_TICKERS
    as_of = date.fromisoformat(args.date)
    live = abs((date.today() - as_of).days) <= 30
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # Capture what the build reads, without changing what it does.
    seen: dict = {}
    orig_fetch, orig_entries = sec_edgar._fetch, sec_edgar._entries
    orig_ticker, orig_rows = fs.yf.Ticker, fs._verified_rows

    def fetch(url):
        try:
            body = orig_fetch(url)
        except requests.HTTPError as exc:  # recorded too: a fund's facts are a 404
            if exc.response is not None:
                seen.setdefault("sec", {})[url] = exc.response.status_code
            raise
        seen.setdefault("sec", {})[url] = body
        return body

    def entries(facts, concept, as_of_, unit="USD"):
        seen.setdefault("used", set()).add((concept, unit))
        return orig_entries(facts, concept, as_of_, unit)

    def ticker_obj(symbol, *a, **k):
        seen["ticker_obj"] = orig_ticker(symbol, *a, **k)
        return seen["ticker_obj"]

    def rows(symbol, day):
        seen["rows"] = orig_rows(symbol, day)
        return seen["rows"]

    sec_edgar._entries, fs.yf.Ticker, fs._verified_rows = entries, ticker_obj, rows
    if args.record:
        # Recordings must hold every SEC response, so bypass the on-disk cache,
        # and take the historical path (as-of-today feeds cannot be replayed).
        sec_edgar._fetch = fetch
        fs._LIVE_WINDOW_DAYS = -1

    failed = 0
    for n, (ticker, kind) in enumerate(tickers, 1):
        safe_ticker_component(ticker)
        seen.clear()
        if args.record:  # a fresh SEC cache per ticker, so its fixture holds every response
            cache = Path(tempfile.mkdtemp(prefix="sec-record-"))
            sec_edgar._cache_dir = lambda cache=cache: cache
        started = time.monotonic()
        try:
            text = fs.build_fact_sheet(ticker, args.date)
        except Exception as exc:  # noqa: BLE001 — the builder promises never to raise
            text = ""
            print(f"{ticker}: build raised {type(exc).__name__}: {exc}", flush=True)
        (out / f"{ticker}.md").write_text(text, encoding="utf-8")
        info: dict = {}
        obj = seen.get("ticker_obj")
        if obj is not None:
            try:
                info = obj.info or {}
            except Exception:  # noqa: BLE001
                info = {}
        problems = check_fact_sheet(text, args.date, info if live else None)
        failed += bool(problems)
        print(f"{n:>2}/{len(tickers)} {ticker:<6} {time.monotonic() - started:5.1f}s "
              f"{'OK' if not problems else 'PROBLEMS'}  ({kind})", flush=True)
        for p in problems:
            print(f"      - {p}", flush=True)

        if args.record:
            used = seen.get("used", set())
            fixture = {
                "ticker": ticker, "kind": kind, "trade_date": args.date,
                "recorded": date.today().isoformat(),
                # Text per URL, or the HTTP error status the SEC answered with.
                "sec": {u: b if isinstance(b, int) else _trim_sec(u, b, ticker, as_of, used)
                        for u, b in seen.get("sec", {}).items()},
                "info": _plain({k: v for k, v in info.items()
                                if isinstance(v, (str, int, float, bool)) or v is None}),
                "balance_sheet": _table(getattr(obj, "quarterly_balance_sheet", None)),
                "income_stmt": _table(getattr(obj, "quarterly_income_stmt", None)),
                "prices": None,
            }
            if seen.get("rows") is not None:
                df = seen["rows"].tail(300)
                fixture["prices"] = {"columns": list(df.columns),
                                     "data": _plain(df.astype(object).values.tolist())}
            _write_fixture(Path(args.record) / f"{safe_ticker_component(ticker)}.json.gz", fixture)
        time.sleep(0.5)

    sec_edgar._fetch, sec_edgar._entries = orig_fetch, orig_entries
    fs.yf.Ticker, fs._verified_rows = orig_ticker, orig_rows
    print(f"\n{len(tickers) - failed}/{len(tickers)} sheets passed; sheets in {out}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
