"""A moving average needs as many sessions as its window; stockstats fills
the early rows from a shorter history, which mislabels a 30-day mean as the
200-day SMA."""

import numpy as np
import pandas as pd

import tradingagents.dataflows.y_finance as yfin


def _ohlcv(n):
    close = np.arange(n, dtype=float) + 1
    return pd.DataFrame({"Date": pd.bdate_range("2026-01-01", periods=n), "Open": close,
                         "High": close, "Low": close, "Close": close, "Volume": 1})


def test_long_average_on_short_history_is_not_available(monkeypatch):
    monkeypatch.setattr(yfin, "load_ohlcv", lambda s, d: _ohlcv(30))
    values = yfin._get_stock_stats_bulk("NEW", "close_50_sma", "2026-02-11")
    assert values[max(values)] == "N/A"


def test_average_with_enough_history_is_kept(monkeypatch):
    monkeypatch.setattr(yfin, "load_ohlcv", lambda s, d: _ohlcv(60))
    values = yfin._get_stock_stats_bulk("OLD", "close_50_sma", "2026-03-25")
    last = max(values)
    assert values[last] != "N/A" and float(values[last]) == np.arange(11, 61).mean()
