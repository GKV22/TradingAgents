"""Validate user-controlled filename components before filesystem access."""

import re
from datetime import date

_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", re.I)


def valid_component(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9_@.^=+-]{1,255}", name)
                and not name.endswith(".") and not _DEVICE.fullmatch(name))


def analysis_date(ticker: str, day: str) -> date:
    from tradingagents.dataflows.utils import safe_ticker_component

    safe_ticker_component(ticker)
    if not valid_component(ticker):
        raise ValueError("Invalid ticker")
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("Use YYYY-MM-DD")
    return parsed
