"""The sweep's invariant checks catch each kind of broken fact sheet."""

from scripts.factsheet_sweep import check_fact_sheet

GOOD = """## Fact sheet for ZZZ as of 2026-12-14
- Decision price: **$100.00**, close on 2026-12-14 (latest complete session on or before the trade date)
- Cash $1,000.0M + short-term investments $500.0M − total debt $300.0M = **net cash $1,200.0M** (vendor 'Net Debt' fields may use other definitions; use this one)
- Market cap at decision price: $10,000.0M; enterprise value: $8,800.0M
- Latest periodic filing public by trade date: 10-Q for period ended 2026-09-30, filed 2026-10-28

| Quarter ended | Revenue | YoY | Receivables | Receivable days |
|---|---:|---:|---:|---:|
| 2025-09-30 | $90.0M | +10.0% | $50.0M | 50 |
| 2025-12-31 | $100.0M | +10.0% | $50.0M | 45 |
| 2026-03-31 | $110.0M | +10.0% | $50.0M | 41 |
| 2026-06-30 | $120.0M | +10.0% | $50.0M | 38 |
| 2026-09-30 | $130.0M | +10.0% | $50.0M | 35 |
- TTM revenue: $460.0M; EV / TTM revenue: 19.1x
- Trailing-12-month GAAP diluted EPS (to 2026-09-30): $2.00 (TTM GAAP net income $200.0M ÷ 100.0M diluted weighted-average shares)
- Trailing-12-month free cash flow (to 2026-09-30): **$150.0M** = operating cash flow $250.0M − capital expenditure $100.0M. Vendor
- Filed 2026-10-28: https://www.sec.gov/Archives/edgar/data/1/x/ex99.htm
"""
VENDOR = {"marketCap": 10.2e9, "financialCurrency": "USD"}


def test_a_consistent_sheet_passes():
    assert check_fact_sheet(GOOD, "2026-12-14", VENDOR) == []


def test_empty_sheet_fails():
    assert check_fact_sheet("", "2026-12-14") == ["the fact sheet is empty"]


def test_look_ahead_dates_are_caught():
    problems = check_fact_sheet(GOOD, "2026-10-01", VENDOR)
    assert any("periodic filing dated 2026-10-28" in p for p in problems)
    assert any("earnings release dated 2026-10-28" in p for p in problems)


def test_arithmetic_errors_are_caught():
    for old, new, words in (
        ("**net cash $1,200.0M**", "**net cash $1,300.0M**", "net cash does not add up"),
        ("enterprise value: $8,800.0M", "enterprise value: $9,800.0M", "enterprise value is not"),
        ("TTM revenue: $460.0M", "TTM revenue: $560.0M", "not the sum of the four"),
        ("$2.00 (TTM", "$20.00 (TTM", "EPS does not match"),
        ("**$150.0M** =", "**$350.0M** =", "free cash flow does not add up"),
    ):
        problems = check_fact_sheet(GOOD.replace(old, new), "2026-12-14", VENDOR)
        assert any(words in p for p in problems), (words, problems)


def test_gap_in_the_quarter_table_is_caught():
    broken = GOOD.replace("| 2026-03-31 | $110.0M", "| 2025-03-31 | $110.0M")
    broken = broken.replace("| 2025-09-30 |", "| 2024-09-30 |")
    text = broken.replace("| 2025-12-31 | $100.0M", "| 2024-12-31 | $100.0M")
    assert any("not consecutive" in p for p in check_fact_sheet(text, "2026-12-14", VENDOR))


def test_share_class_or_currency_error_in_market_cap_is_caught():
    assert any("far from the vendor" in p
               for p in check_fact_sheet(GOOD, "2026-12-14", {"marketCap": 10.2e12}))
    assert any("reports in TWD" in p
               for p in check_fact_sheet(GOOD, "2026-12-14", {"financialCurrency": "TWD"}))


def test_a_step_that_raised_is_caught():
    text = GOOD + "\n### Data gaps\n- SEC EDGAR unavailable (HTTPError)\n"
    assert any("failed with an exception" in p for p in check_fact_sheet(text, "2026-12-14"))


def test_only_the_revenue_table_feeds_the_ttm_check():
    # A second table (deferred revenue) follows; its rows are not revenue.
    deferred = ("\n| Quarter ended | Deferred revenue | Change in quarter |\n|---|---:|---:|\n"
                "| 2026-09-30 | $999.0M | $1.0M |\n")
    text = GOOD + deferred
    assert check_fact_sheet(text, "2026-12-14", VENDOR) == []
