"""Shared 5-tier rating vocabulary and a deterministic heuristic parser.

The same five-tier scale (Buy, Overweight, Hold, Underweight, Sell) is used by:
- The Research Manager (investment plan recommendation)
- The Portfolio Manager (final position decision)
- The signal processor (rating extracted for downstream consumers)
- The memory log (rating tag stored alongside each decision entry)

Centralising it here avoids drift between those call sites.
"""

from __future__ import annotations

import re

# Canonical, ordered 5-tier scale (most bullish to most bearish).
RATINGS_5_TIER: tuple[str, ...] = (
    "Buy", "Overweight", "Hold", "Underweight", "Sell",
)

_RATING_SET = {r.lower() for r in RATINGS_5_TIER}

# Returned when no rating can be read. Deliberately not one of the five tiers:
# an unreadable decision must not be recorded or shown as a Hold call.
UNKNOWN_RATING = "Unknown"

_RATING_LABEL_RE = re.compile(
    r"^[ \t#>*_-]*(?:\d+[.)]\s*)?(?:final\s+|portfolio\s+)?rating[* \t]*[:\-][* \t]*"
    r"(buy|overweight|hold|underweight|sell)[* \t]*(?:\((?![^)\n]*\b(?:buy|overweight|hold|underweight|sell)\b)[^)\n]*\))?[. \t]*\r?$", re.I | re.M
)


def parse_rating(text: str, default: str = UNKNOWN_RATING) -> str:
    """Only a single unambiguous conclusion can become a rating."""
    values = {s.capitalize() for s in _RATING_LABEL_RE.findall(text or "")}
    labels = re.findall(r"(?im)^[ \t#>*_-]*(?:\d+[.)]\s*)?(?:final\s+|portfolio\s+)?rating[* \t]*[:\-]", text or "")
    if len(labels) > len(_RATING_LABEL_RE.findall(text or "")):
        return default
    bare = (text or "").strip(" \n\r\t*").lower()
    if bare in _RATING_SET:
        values.add(bare.capitalize())
    return values.pop() if len(values) == 1 else default
