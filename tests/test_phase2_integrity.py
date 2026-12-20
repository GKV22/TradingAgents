from datetime import date, timedelta

import pytest

from tradingagents.dataflows.financial_measures import freeze
from tradingagents.dataflows.sec_edgar import valid_year
from tradingagents.dataflows.stockstats_utils import history_too_short


@pytest.mark.parametrize("days", [364, 365, 366, 371])
def test_four_consecutive_fiscal_quarters(days):
    start = date(2024, 1, 1)
    periods = [(start + timedelta(days=i * 91), start + timedelta(days=i * 91 + 90))
               for i in range(3)] + [(start + timedelta(days=273), start + timedelta(days=days - 1))]
    assert valid_year(periods)
    assert not valid_year([periods[0], periods[1], periods[1], periods[2]])
    for shift in (-1, 1):
        assert not valid_year(periods[:3] + [(periods[3][0] + timedelta(days=shift), periods[3][1])])


def test_filing_revision_cutoff():
    tag = "StockholdersEquity"
    rows = [{"end": "2025-12-31", "filed": filed, "val": value}
            for filed, value in [("2026-02-11", 100), ("2026-03-21", 150)]]
    facts = {"facts": {"us-gaap": {tag: {"units": {"USD": rows}}}}}
    archived = freeze(facts, date(2026, 3, 1))
    assert archived["facts"]["us-gaap"][tag]["units"]["USD"] == rows[:1]


@pytest.mark.parametrize("n", [50, 200])
def test_partial_sma_windows_never_qualify(n):
    assert history_too_short(f"close_{n}_sma", n - 1)
    assert not history_too_short(f"close_{n}_sma", n)
