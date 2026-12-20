"""Valuation multiples of similar companies, chosen by code. Never raises."""
from __future__ import annotations

import math

import numpy as np
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

from .utils import safe_ticker_component

MAX_LOOKUPS, MAX_PEERS, MIN_PEERS = 16, 8, 4
SIZE_BAND = 5
_MULTIPLES = {"forward_pe": "forwardPE", "ev_ebitda": "enterpriseToEbitda", "price_book": "priceToBook"}


def _empty():
    return {"symbols": [], "forward_pe": None, "ev_ebitda": None, "price_book": None}


def _positive(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _candidates(symbol, key, weight_of_self):
    table = yf.Industry(key).top_companies["market weight"]
    table = table[[s for s in table.index if isinstance(s, str) and s != symbol and "." not in s]]
    safe = []
    for name in table.index:
        try:
            safe.append(safe_ticker_component(name))
        except ValueError:
            continue
    table = table[safe]
    table = table[table > 0]
    if weight_of_self:
        return list((np.log(table) - math.log(weight_of_self)).abs().sort_values(kind="stable").index)
    return list(table.sort_values(kind="stable").index)


def peer_multiples(symbol: str, info: dict) -> dict:
    out = _empty()
    try:
        key, cap = info.get("industryKey"), info.get("marketCap")
        if not key or not _positive(cap):
            return out
        own = yf.Industry(key).top_companies["market weight"].get(symbol)
        names = _candidates(symbol, key, own if _positive(own) else None)[:MAX_LOOKUPS]
        found = {name: [] for name in _MULTIPLES}
        for name in names:
            if len(out["symbols"]) >= MAX_PEERS:
                break
            try:
                peer = yf.Ticker(name).info
            except YFRateLimitError:
                break
            except Exception:  # noqa: BLE001 - one company's failure skips that company
                continue
            size = peer.get("marketCap")
            if (peer.get("currency") != "USD" or peer.get("financialCurrency") != "USD"
                    or not _positive(size) or not cap / SIZE_BAND <= size <= cap * SIZE_BAND):
                continue
            out["symbols"].append(name)
            for label, field in _MULTIPLES.items():
                if _positive(peer.get(field)):
                    found[label].append(float(peer[field]))
        for label, values in found.items():
            if len(values) >= MIN_PEERS:
                low, median, high = np.percentile(values, [25, 50, 75])
                out[label] = {"n": len(values), "median": float(median), "low": float(low), "high": float(high)}
    except Exception:  # noqa: BLE001 - the peer comparison must never stop a run
        return _empty()
    return out
