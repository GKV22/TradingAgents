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

# PR #14's Portfolio Manager definitions, shared so every agent reads the same scale.
RATING_DEFINITIONS = """- **Buy**: Buy now, with strong conviction
- **Overweight**: Favourable; build a position gradually
- **Hold**: Neutral return outlook supported by evidence. Record unmet entry triggers separately
- **Underweight**: Unfavourable; avoid, and holders should reduce
- **Sell**: Avoid; holders should exit"""

# Returned when no rating can be read. Deliberately not one of the five tiers:
# an unreadable decision must not be recorded or shown as a Hold call.
UNKNOWN_RATING = "Unknown"

# Matches "Rating: X" / "rating - X" / "Rating: **X**" — tolerates markdown
# bold wrappers and either a colon or hyphen separator.
_RATING_LABEL_RE = re.compile(r"\brating\b.*?[:\-][\s*]*(\w+)", re.IGNORECASE)


def parse_rating(text: str, default: str = UNKNOWN_RATING) -> str:
    """Heuristically extract a 5-tier rating from prose text.

    Only an explicit "Rating: X" label counts (tolerant of markdown bold).
    A rating word elsewhere in prose ("investors who hold", "will buy back
    shares") is not a rating, so text without the label gives ``default``
    ("Unknown") rather than a guess.
    """
    for line in text.splitlines():
        m = _RATING_LABEL_RE.search(line)
        if m and m.group(1).lower() in _RATING_SET:
            return m.group(1).capitalize()

    return default


# A standalone negative answer in a legacy report is different from a
# restriction with a reason such as "No audited figures are available".
_DO_NOT_TRADE_RE = re.compile(
    r"^[ \t]*(?:\*\*)?DO NOT TRADE(?:\*\*)?:(?:\*\*)?[ \t]*(.*)$",
    re.MULTILINE | re.IGNORECASE,
)
_NEGATIVE_ANSWER = re.compile(r"(?:(?:no|false)(?:\s+[–—-]\s+.+)?|not|none|n/a)\.?", re.IGNORECASE)


def is_do_not_trade(text: str) -> bool:
    """True when the decision carries the "**DO NOT TRADE**:" line the PM renderer
    writes beside the rating, before the Executive Summary. Prose elsewhere that
    mentions not trading is not the flag."""
    head = (text or "").split("**Executive Summary**", 1)[0]
    return any(
        not _NEGATIVE_ANSWER.fullmatch(match.group(1).strip().strip("*").strip())
        for match in _DO_NOT_TRADE_RE.finditer(head)
    )
