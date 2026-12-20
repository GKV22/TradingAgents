"""Measured evidence: things that have already happened. Pure arithmetic, no I/O."""

from __future__ import annotations

import math

import pandas as pd

from tradingagents.outcomes import US_SECTORS

_CHANGE_PCT = 2.0
_POINTS = 5.0
_MIN_SESSIONS = 127
_INDUSTRY_FUNDS = (("semiconductor", "SOXX"), ("software", "IGV"))


def _count(frame, column):
    try:
        value = float(frame.loc["+1y", column])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def estimate_change(trend, revisions) -> dict | None:
    """Next-year EPS estimate now against 90 days ago, checked against recent revisions."""
    new, old = _count(trend, "current"), _count(trend, "90daysAgo")
    if new is None or old is None or old <= 0:
        return None
    change = round((new - old) / old * 100, 9)
    up, down = _count(revisions, "upLast30days"), _count(revisions, "downLast30days")
    score = 1 if change >= _CHANGE_PCT else -1 if change <= -_CHANGE_PCT else 0
    if up is not None and down is not None and (
            (score > 0 and down > up) or (score < 0 and up > down)):
        score = 0
    return {"change_pct": change, "old": old, "new": new, "up": up, "down": down, "score": score}


def sector_fund(sector, industry) -> str | None:
    name = str(industry or "").strip().lower()
    for prefix, fund in _INDUSTRY_FUNDS:
        if name.startswith(prefix):
            return fund
    if name.startswith("banks") and "regional" in name:
        return "KRE"
    return US_SECTORS.get(str(sector or "").strip().lower())


def sector_strength(closes: pd.Series, fund: pd.Series) -> dict | None:
    """Share return minus fund return over 63 and 126 sessions, on shared dates."""
    both = pd.concat([closes, fund], axis=1, join="inner").dropna()
    if len(both) < _MIN_SESSIONS:
        return None
    stock, etf = both.iloc[:, 0], both.iloc[:, 1]
    # Retain the paired observations needed to independently verify both spreads.
    observations = {str(n): [float(stock.iloc[-n - 1]), float(etf.iloc[-n - 1])]
                    for n in (0, 63, 126)}
    if not all(math.isfinite(v) and v > 0 for pair in observations.values() for v in pair):
        return None
    points = {n: round((stock.iloc[-1] / stock.iloc[-n - 1] - etf.iloc[-1] / etf.iloc[-n - 1]) * 100, 6)
              for n in (63, 126)}
    score = (1 if min(points.values()) >= _POINTS else -1 if max(points.values()) <= -_POINTS else 0)
    return {"points_63": points[63], "points_126": points[126], "score": score,
            "closes": observations}


def net_step(*scores) -> int:
    total = sum(scores)
    return (total > 0) - (total < 0)


def constant_multiple(price, eps_this_year, eps_next_year) -> float | None:
    """Price at today's P/E on next year's EPS. A reference, not a forecast."""
    values = (price, eps_this_year, eps_next_year)
    if any(v is None or not math.isfinite(v) or v <= 0 for v in values):
        return None
    return price / eps_this_year * eps_next_year
