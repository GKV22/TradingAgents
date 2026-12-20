import pandas as pd
import pytest

from tradingagents.dataflows import evidence as ev


def tables(old, new, up, down):
    return (pd.DataFrame({"current": [new], "90daysAgo": [old]}, index=["+1y"]),
            pd.DataFrame({"upLast30days": [up], "downLast30days": [down]}, index=["+1y"]))


@pytest.mark.parametrize("old,new,up,down,score", [
    (100, 69, 0, 14, -1), (100, 102, 3, 1, 1), (100, 101.9, 9, 0, 0), (100, 98, 1, 4, -1),
    (100, 105, 1, 6, 0),      # analysts now point the other way
    (100, 95, 6, 1, 0), (100, 105, None, None, 1)])
def test_forecast_change_score(old, new, up, down, score):
    out = ev.estimate_change(*tables(old, new, up, down))
    assert out["score"] == score and out["change_pct"] == pytest.approx(new - old)


@pytest.mark.parametrize("old", [0, -0.5, None])
def test_no_percentage_from_a_loss_or_a_gap(old):
    assert ev.estimate_change(*tables(old, 1.0, 5, 0)) is None


def test_missing_tables_are_not_an_error():
    assert ev.estimate_change(None, None) is None
    assert ev.estimate_change(pd.DataFrame(), pd.DataFrame()) is None


@pytest.mark.parametrize("sector,industry,fund", [
    ("Technology", "Semiconductors", "SOXX"), ("Technology", "Software - Application", "IGV"),
    ("Financial Services", "Banks - Regional", "KRE"), ("Financial Services", "Banks - Diversified", "XLF"),
    ("Consumer Cyclical", "Resorts & Casinos", "XLY"), ("", "", None)])
def test_sector_fund(sector, industry, fund):
    assert ev.sector_fund(sector, industry) == fund


def series(r63, r126, n=200):
    """Ends at 100 with the given returns over 63 and 126 sessions."""
    s = pd.Series(100.0, index=pd.bdate_range("2026-01-01", periods=n))
    s.iloc[-64], s.iloc[-127] = 100 / (1 + r63 / 100), 100 / (1 + r126 / 100)
    return s


@pytest.mark.parametrize("a,b,score", [(5, 5, 1), (6, 4.9, 0), (-5, -9, -1), (-6, 6, 0)])
def test_sector_score_needs_both_windows(a, b, score):
    out = ev.sector_strength(series(a, b), series(0, 0))
    assert (out["score"], round(out["points_63"], 6), round(out["points_126"], 6)) == (score, a, b)


def test_short_history_is_unavailable():
    assert ev.sector_strength(series(5, 5).tail(120), series(0, 0)) is None


def test_net_step_is_never_more_than_one():
    assert [ev.net_step(*s) for s in ((1, 1), (1, 0), (1, -1), (-1, -1), ())] == [1, 1, 0, -1, 0]


def test_constant_multiple_matches_the_design_example():
    assert ev.constant_multiple(39.03, 3.11, 3.5921) == pytest.approx(45.08, abs=.01)
    assert ev.constant_multiple(39.03, -1, 2) is None
