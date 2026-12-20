"""Append-only markdown decision log for TradingAgents."""

import re
import sqlite3
import uuid
from contextlib import closing
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

from tradingagents.agents.utils.rating import parse_rating


def _serialized(write):
    """Serialize complete read-modify-replace cycles across web and CLI processes."""
    @wraps(write)
    def locked(self, *args, **kwargs):
        if not self._log_path:
            return
        lock_path = self._log_path.with_name(self._log_path.name + ".lock.sqlite3")
        with closing(sqlite3.connect(lock_path, timeout=15)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            return write(self, *args, **kwargs)
    return locked


class TradingMemoryLog:
    """Append-only markdown log of trading decisions and reflections."""

    # HTML comment: cannot appear in LLM prose output, safe as a hard delimiter
    _SEPARATOR = "\n\n<!-- ENTRY_END -->\n\n"
    # Precompiled patterns — avoids re-compilation on every load_entries() call
    _DECISION_RE = re.compile(r"DECISION:\n(.*?)(?=\nREFLECTION:|\Z)", re.DOTALL)
    _REFLECTION_RE = re.compile(r"REFLECTION:\n(.*?)$", re.DOTALL)

    def __init__(self, config: dict = None):
        cfg = config or {}
        self._log_path = None
        path = cfg.get("memory_log_path")
        if path:
            self._log_path = Path(path).expanduser()
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
        # Optional cap on resolved entries. None disables rotation.
        self._max_entries = cfg.get("memory_log_max_entries")

    # --- Write path (Phase A) ---

    def _replace(self, text):
        tmp = self._log_path.with_name(uuid.uuid4().hex + ".tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            # Under the lock, replace an abandoned legacy staging file without
            # following symlinks or opening an existing file for writing.
            staging = self._log_path.with_suffix(".tmp")
            if staging != self._log_path:
                tmp.replace(staging)
                staging.replace(self._log_path)
            else:
                tmp.replace(self._log_path)
        finally:
            tmp.unlink(missing_ok=True)

    @_serialized
    def store_decision(
        self,
        ticker: str,
        trade_date: str,
        final_trade_decision: str,
        rating: str | None = None,
    ) -> None:
        """Record a pending decision at the end of a run. No LLM call.

        A rerun for the same ticker and date replaces the earlier entry
        (pending or already scored), so there is one lesson per date and it
        judges the decision the user saw last.
        """
        if not self._log_path:
            return
        rating = rating or parse_rating(final_trade_decision)
        if any(re.search(r"[|\r\n\[\]]", x) for x in (ticker, trade_date, rating)):
            raise ValueError("invalid memory tag")
        final_trade_decision = final_trade_decision.replace("<!-- ENTRY_END -->", "[entry delimiter]")
        tag = f"[{trade_date} | {ticker} | {rating} | pending]"
        entry = f"{tag}\n\nDECISION:\n{final_trade_decision}{self._SEPARATOR}"
        text = self._log_path.read_text(encoding="utf-8") if self._log_path.exists() else ""
        prefix = f"[{trade_date} | {ticker} |"
        kept = [b for b in text.split(self._SEPARATOR) if b.strip() and not b.strip().startswith(prefix)]
        self._replace(self._SEPARATOR.join(kept + [entry]))

    # --- Read path (Phase A) ---

    def load_entries(self) -> list[dict]:
        """Parse all entries from log. Returns list of dicts."""
        if not self._log_path or not self._log_path.exists():
            return []
        text = self._log_path.read_text(encoding="utf-8")
        raw_entries = [e.strip() for e in text.split(self._SEPARATOR) if e.strip()]
        entries = []
        for raw in raw_entries:
            parsed = self._parse_entry(raw)
            if parsed:
                entries.append(parsed)
        return entries

    def get_pending_entries(self) -> list[dict]:
        """Return entries with outcome:pending (for Phase B)."""
        return [e for e in self.load_entries() if e.get("pending")]

    def get_past_context(self, ticker: str, n_same: int = 5, n_cross: int = 3,
                         before: str | None = None) -> str:
        """Return formatted past context string for agent prompt injection.

        ``before`` is the trade date of the run asking: only lessons whose
        outcome was known by then are shown, so a rerun of a past date never
        sees how its own (or a later) decision turned out.
        """
        entries = [e for e in self.load_entries()
                   if not e.get("pending") and (before is None or self._known_by(e, before))]
        if not entries:
            return ""

        same, cross = [], []
        for e in reversed(entries):
            if len(same) >= n_same and len(cross) >= n_cross:
                break
            if e["ticker"] == ticker and len(same) < n_same:
                same.append(e)
            elif e["ticker"] != ticker and len(cross) < n_cross:
                cross.append(e)

        if not same and not cross:
            return ""

        parts = []
        if same:
            parts.append(f"Past analyses of {ticker} (most recent first):")
            parts.extend(self._format_full(e) for e in same)
        if cross:
            parts.append("Recent cross-ticker lessons:")
            parts.extend(self._format_reflection_only(e) for e in cross)
        return "\n\n".join(parts)

    # --- Update path (Phase B) ---

    def update_with_outcome(
        self,
        ticker: str,
        trade_date: str,
        raw_return: float,
        alpha_return: float,
        holding_days: int,
        reflection: str,
    ) -> None:
        """Replace pending tag and append REFLECTION section using atomic write.

        Finds the first pending entry matching (trade_date, ticker), updates
        its tag with return figures, and appends a REFLECTION section.  Uses
        a temp-file + os.replace() so a crash mid-write never corrupts the log.
        """
        self.batch_update_with_outcomes([{
            "ticker": ticker, "trade_date": trade_date, "raw_return": raw_return,
            "alpha_return": alpha_return, "holding_days": holding_days, "reflection": reflection,
        }])

    @_serialized
    def batch_update_with_outcomes(self, updates: list[dict]) -> None:
        """Apply multiple outcome updates in a single read + atomic write.

        Each element of updates must have keys: ticker, trade_date,
        raw_return, alpha_return, holding_days, reflection.
        """
        if not self._log_path or not self._log_path.exists() or not updates:
            return

        text = self._log_path.read_text(encoding="utf-8")
        blocks = text.split(self._SEPARATOR)

        # Build lookup keyed by (trade_date, ticker) for O(1) dispatch
        update_map = {(u["trade_date"], u["ticker"]): u for u in updates}

        new_blocks = []
        for block in blocks:
            stripped = block.strip()
            if not stripped:
                new_blocks.append(block)
                continue

            lines = stripped.splitlines()
            tag_line = lines[0].strip()

            fields = [f.strip() for f in tag_line[1:-1].split("|")]
            key = tuple(fields[:2])
            upd = update_map.get(key)
            if not upd or not tag_line.endswith("| pending]") or len(fields) != 4:
                new_blocks.append(block)
                continue
            if "expected_decision" in upd and upd["expected_decision"] != self._parse_entry(stripped)["decision"]:
                new_blocks.append(block)
                continue
            trade_date, ticker, rating, _ = fields
            known = (" | " + date.fromisoformat(upd["known_at"]).isoformat()) if upd.get("known_at") else ""
            tag = (f"[{trade_date} | {ticker} | {rating} | {upd['raw_return']:+.1%}"
                   f" | {upd['alpha_return']:+.1%} | {upd['holding_days']}d{known}]")
            rest = "\n".join(lines[1:]).lstrip()
            reflection = upd["reflection"].replace("<!-- ENTRY_END -->", "[entry delimiter]")
            new_blocks.append(f"{tag}\n\n{rest}\n\nREFLECTION:\n{reflection}")
            del update_map[key]

        new_blocks = self._apply_rotation(new_blocks)
        new_text = self._SEPARATOR.join(new_blocks)
        self._replace(new_text)

    # --- Helpers ---

    def _apply_rotation(self, blocks: list[str]) -> list[str]:
        """Drop oldest resolved blocks when their count exceeds max_entries.

        Pending blocks are always kept (they represent unprocessed work).
        Returns ``blocks`` unchanged when rotation is disabled or under cap.
        """
        if not self._max_entries or self._max_entries <= 0:
            return blocks

        # Tag each block with (kept, is_resolved) by parsing tag-line markers.
        decisions = []
        for block in blocks:
            stripped = block.strip()
            if not stripped:
                decisions.append((block, False))
                continue
            tag_line = stripped.splitlines()[0].strip()
            is_resolved = (
                tag_line.startswith("[")
                and tag_line.endswith("]")
                and not tag_line.endswith("| pending]")
            )
            decisions.append((block, is_resolved))

        resolved_count = sum(1 for _, r in decisions if r)
        if resolved_count <= self._max_entries:
            return blocks

        to_drop = resolved_count - self._max_entries
        kept: list[str] = []
        for block, is_resolved in decisions:
            if is_resolved and to_drop > 0:
                to_drop -= 1
                continue
            kept.append(block)
        return kept

    @staticmethod
    def _known_by(entry: dict, day: str) -> bool:
        """True when the entry's holding period had ended by ``day``.

        The tag gives the period in trading sessions ("21d"); a calendar span
        of 7/5 of that plus 4 days covers weekends and holidays.
        """
        try:
            start = date.fromisoformat(str(entry["date"])[:10])
            limit = date.fromisoformat(str(day)[:10])
            if entry.get("known_at"):
                return date.fromisoformat(entry["known_at"]) < limit
        except (KeyError, ValueError):
            return False
        m = re.match(r"(\d+)d$", str(entry.get("holding") or ""))
        sessions = int(m.group(1)) if m else 21
        return start + timedelta(days=int(sessions * 7 / 5) + 4) <= limit

    def _parse_entry(self, raw: str) -> dict | None:
        lines = raw.strip().splitlines()
        if not lines:
            return None
        tag_line = lines[0].strip()
        if not (tag_line.startswith("[") and tag_line.endswith("]")):
            return None
        fields = [f.strip() for f in tag_line[1:-1].split("|")]
        if len(fields) < 4:
            return None
        entry = {
            "date": fields[0],
            "ticker": fields[1],
            "rating": fields[2],
            "pending": fields[3] == "pending",
            "raw": fields[3] if fields[3] != "pending" else None,
            "alpha": fields[4] if len(fields) > 4 else None,
            "holding": fields[5] if len(fields) > 5 else None,
            "known_at": fields[6] if len(fields) > 6 else None,
        }
        body = "\n".join(lines[1:]).strip()
        decision_match = self._DECISION_RE.search(body)
        reflection_match = self._REFLECTION_RE.search(body)
        entry["decision"] = decision_match.group(1).strip() if decision_match else ""
        entry["reflection"] = reflection_match.group(1).strip() if reflection_match else ""
        return entry

    def _format_full(self, e: dict) -> str:
        raw = e["raw"] or "n/a"
        alpha = e["alpha"] or "n/a"
        holding = e["holding"] or "n/a"
        tag = f"[{e['date']} | {e['ticker']} | {e['rating']} | {raw} | {alpha} | {holding}]"
        parts = [tag, f"DECISION:\n{e['decision']}"]
        if e["reflection"]:
            parts.append(f"REFLECTION:\n{e['reflection']}")
        return "\n\n".join(parts)

    def _format_reflection_only(self, e: dict) -> str:
        tag = f"[{e['date']} | {e['ticker']} | {e['rating']} | {e['raw'] or 'n/a'}]"
        if e["reflection"]:
            return f"{tag}\n{e['reflection']}"
        text = e["decision"][:300]
        suffix = "..." if len(e["decision"]) > 300 else ""
        return f"{tag}\n{text}{suffix}"
