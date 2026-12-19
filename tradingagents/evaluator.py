"""Post-analysis evaluation pipeline.

After each run the Report Critic emits markdown with an embedded YAML block.
This module:
  1. Extracts and parses that YAML
  2. Appends a structured record to ``policy_memory/evaluation_log.jsonl``
  3. Writes pending policy candidate YAML files for human review
  4. Writes a case memory JSON for outcome tracking at fixed horizons
  5. Exposes ``load_approved_policies()`` — called at run start to inject
     standing rules into every agent via ``research_policies`` state field

Directory layout (repo-root/policy_memory/):
  evaluation_log.jsonl    — one JSON line per run
  candidates/             — pending YAML files (status: pending)
  policies/               — approved YAML files (status: approved)
  cases/                  — per-run case JSON for outcome tracking
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import date as date_type, datetime, timedelta, timezone
from typing import Any

import yaml

from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.policy_store import (
    CANDIDATES_DIR,
    CASES_DIR,
    EVAL_LOG,
    POLICIES_DIR,
    POLICY_MEMORY_DIR,  # re-exported so callers can import from either module
    POLICY_TAG_VOCABULARY,
)

logger = logging.getLogger(__name__)

_SEVERITY_ORDER = {"critical": 0, "major": 1, "moderate": 2, "minor": 3}

# A policy id becomes a file name. Ids are generated as upper-case letters,
# digits and hyphens; anything else (a path separator, "..") is refused so a
# request cannot reach a file outside the candidates folder.
_POLICY_ID_RE = re.compile(r"[A-Z0-9-]{1,64}")


def _valid_policy_id(policy_id: str) -> bool:
    return isinstance(policy_id, str) and _POLICY_ID_RE.fullmatch(policy_id) is not None


# The error categories the critic prompt offers. The category becomes part of a
# file name, so anything else (free text from the model) becomes "RULE".
_CRITIC_CATEGORIES = frozenset({
    "arithmetic_inconsistency", "technical_misclassification", "unsupported_causality",
    "echo_chamber", "valuation_error", "missing_source",
})


def _write_json_atomically(path, data: dict) -> None:
    """Write to a temporary file, then swap it in: never a half-written file."""
    tmp = path.with_name(path.name + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _ensure_dirs() -> None:
    for d in (POLICY_MEMORY_DIR, CANDIDATES_DIR, POLICIES_DIR, CASES_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _extract_yaml(text: str) -> dict:
    """Pull the first ```yaml ... ``` fence out of critic markdown."""
    match = re.search(r"```yaml\s*\n(.*?)```", text, re.DOTALL)
    if not match:
        return {}
    try:
        from tradingagents.integrity import _AuditLoader
        if len(match.group(1)) > 100_000:
            return {}
        data = yaml.load(match.group(1), Loader=_AuditLoader)
        json.dumps(data, allow_nan=False)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_PRICE_RE = re.compile(
    r"[$€£¥]\s?\d"                                                     # $9.81
    r"|\b\d+(?:\.\d+)?\s?(?:BRL|USD|EUR|GBP|CHF|CAD|JPY|CNY|HKD|INR)\b"  # 9.59 BRL
    r"|\b(?:below|above|under|over|at|near)\s+\d+\.\d+(?![\dx×%])"      # below 9.81, not 0.5x ATR
    r"|\b\d{4}-\d{2}-\d{2}\b",                                           # 2026-10-07
    re.IGNORECASE,
)


def _is_ticker_specific(rule: str, ticker: str) -> bool:
    """True when a proposed rule names the ticker or a concrete price level.

    Such rules (e.g. "require a failure below $9.81") only make sense for the
    run that produced them; approved as universal they leak into every later
    analysis.
    """
    if ticker and re.search(rf"\b{re.escape(ticker)}\b", rule):
        return True
    return bool(_PRICE_RE.search(rule))


def _write_policy_candidate(error: dict, run_id: str, ticker: str) -> int:
    """Write one candidate rule; return 1 if written, 0 if skipped."""
    rule = error.get("correction", "") or ""
    if not isinstance(rule, str) or not rule.strip() or _is_ticker_specific(rule, ticker):
        return 0

    scope = error.get("policy_scope", [])
    if not isinstance(scope, list) or not all(isinstance(tag, str) for tag in scope):
        return 0
    unknown = [t for t in scope if t not in POLICY_TAG_VOCABULARY]

    short = str(uuid.uuid4())[:8].upper()
    category = str(error.get("category") or "").strip().lower()
    cat = category.upper().replace("_", "-") if category in _CRITIC_CATEGORIES else "RULE"
    policy_id = f"{cat}-{short}"
    if not _valid_policy_id(policy_id):  # cannot happen with the fixed list; never write it
        return 0

    candidate: dict[str, Any] = {
        "policy_id": policy_id,
        # Unknown tags are kept (not dropped to []), so the rule stays inert
        # rather than silently becoming universal; flagged for review.
        "applies_to": scope,
        "category": error.get("category", ""),
        "severity": error.get("severity", "moderate"),
        "rule": rule,
        "example_claim": error.get("claim", ""),
        "example_issue": error.get("issue", ""),
        "created_from": run_id,
        "example_ticker": ticker,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if unknown:
        candidate["unknown_scope_tags"] = unknown

    path = CANDIDATES_DIR / f"{policy_id}.yaml"
    with path.open("w", encoding="utf-8") as f:
        yaml.dump(candidate, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
    return 1


@contextmanager
def _ledger():
    """Use local SQLite unless the operator explicitly selected PostgreSQL.

    A configured but unavailable PostgreSQL must surface an error, never
    silently create a different history. No market I/O within transactions.
    """
    dsn = os.getenv("TRADINGAGENTS_POSTGRES_DSN")
    if dsn:
        import psycopg
        db = psycopg.connect(dsn, connect_timeout=5)
    else:
        CASES_DIR.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(CASES_DIR / "research.sqlite3", timeout=15)
    try:
        with db:
            if dsn:
                db.execute("SELECT pg_advisory_xact_lock(348911103)")
            else:
                db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS research_cases (
                          run_id TEXT PRIMARY KEY, first_key TEXT UNIQUE,
                          document TEXT NOT NULL)""")

            def query(sql, *args):
                return db.execute(sql.replace("?", "%s") if dsn else sql, args)
            yield query
    finally:
        db.close()


def _cases():
    with _ledger() as query:
        return [json.loads(r[0]) for r in query("SELECT document FROM research_cases")]


def _insert(case):
    with _ledger() as query:
        old = query("SELECT document FROM research_cases WHERE run_id=?", case["case_id"]).fetchone()
        if old:
            saved = json.loads(old[0])
            if any(saved[k] != case[k] for k in ("ticker", "date", "final_decision_text", "rating", "eligible")):
                raise ValueError("run id belongs to a different decision")
            return saved, False
        key = None
        if case["eligible"]:
            key = "|".join((case["mode"], case["ticker"].upper(), case["date"]))
            if query("SELECT run_id FROM research_cases WHERE first_key=?", key).fetchone():
                key = None
        case["primary"] = key is not None
        query("INSERT INTO research_cases VALUES(?, ?, ?)",
              case["case_id"], key, json.dumps(case, allow_nan=False))
        return case, True


def _persist_outcomes(case, new, issue, today):
    # Merge fresh outcomes with concurrent writes, never undo a recorded result.
    with _ledger() as query:
        raw = query("SELECT document FROM research_cases WHERE run_id=?", case["case_id"]).fetchone()
        saved = json.loads(raw[0])
        before = len(saved["outcomes"])
        for review, observation in new.items():
            saved["outcomes"].setdefault(review, observation)
        if issue:
            saved["outcome_problem"] = {"date": today.isoformat(), "reason": issue}
        else:
            saved.pop("outcome_problem", None)
        query("UPDATE research_cases SET document=? WHERE run_id=?",
              json.dumps(saved, allow_nan=False), saved["case_id"])
        _write_json_atomically(CASES_DIR / (saved["case_id"] + ".json"), saved)
        return len(saved["outcomes"]) - before


def _score_new(today, close_fn):
    from tradingagents.outcomes import _window, load_closes, lookup_closes
    cache = {}
    written = 0
    cutoff = today - timedelta(days=1)
    for case in _cases():
        due = [d for d in case["review_dates"] if d not in case["outcomes"] and d < today.isoformat()]
        if not due:
            continue
        new, issue, prices = {}, None, {}
        for symbol in (case["ticker"], case["benchmark"], case["sector_benchmark"]):
            if not symbol:
                continue
            try:
                safe_ticker_component(symbol)
                if close_fn is _close_on_or_before:
                    if symbol not in cache:
                        cache[symbol] = load_closes(symbol, cutoff)
                    prices[symbol] = cache[symbol]
                else:
                    prices[symbol] = lookup_closes(close_fn, symbol, date_type.fromisoformat(case["date"]),
                                                   date_type.fromisoformat(max(due)))
            except Exception:
                logger.warning("Outcome prices unavailable for case %s", case["case_id"])
        for d in due:
            try:
                new[d] = _window(case, d, prices)
            except (LookupError, TypeError, ValueError, ArithmeticError):
                issue = "Unavailable or misaligned sessions"
        written += _persist_outcomes(case, new, issue, today)
    return written


def performance(days=30, mode=""):
    from tradingagents.outcomes import summarize
    return summarize(_cases(), days, mode)


def sync_memory(memory):
    """Use the same 30-calendar-day matched observations as the dashboard."""
    pending = {(r["ticker"], r["date"]): r["decision"] for r in memory.get_pending_entries()}
    if not pending:
        return 0
    updates = []
    for case in _cases():
        key = (case["ticker"], case["date"])
        if not case["primary"] or pending.get(key) != case["final_decision_text"].strip():
            continue
        review = (date_type.fromisoformat(case["date"]) + timedelta(days=30)).isoformat()
        observation = case["outcomes"].get(review)
        if observation:
            updates.append({
                "ticker": key[0], "trade_date": key[1], "raw_return": observation["return_pct"] / 100,
                "alpha_return": observation["excess_return_pct"] / 100, "holding_days": 30,
                "expected_decision": pending[key], "known_at": observation["recorded_at"][:10],
                "reflection": (f"Security vs {observation['benchmark']} from {observation['entry_close_date']} "
                            f"to {observation['review_close_date']}. No inference about causality or fills."),
            })
    if updates:
        memory.batch_update_with_outcomes(updates)
    return len(updates)


# ── Outcomes: what happened after each saved decision ─────────────────────


def _benchmark_for(ticker: str) -> str:
    """Benchmark index for ``ticker``, from the config the reflection step uses."""
    from tradingagents.outcomes import benchmark_for
    return benchmark_for(ticker)


# A close more than this many days before the date asked for is not "that
# day's close": the ticker stopped trading (halt, delisting) or data is missing.
# Four days covers a weekend next to a holiday.
_MAX_CLOSE_GAP_DAYS = 4

_outcome_lock = threading.Lock()


def _close_on_or_before(symbol: str, day: str) -> tuple[float, str] | None:
    """Last close on or before ``day`` and its date; prices are adjusted for splits and dividends."""
    from tradingagents.dataflows.stockstats_utils import load_ohlcv

    rows = load_ohlcv(symbol, day)
    if not len(rows):
        return None
    last = rows.iloc[-1]
    return float(last["Close"]), str(last["Date"])[:10]


def _close_near(close_fn, symbol: str, day: str) -> tuple[float, str]:
    """``close_fn``'s close for ``day``, refused when it is from well before that day."""
    found = close_fn(symbol, day)
    if not found or not found[0]:
        raise LookupError(f"no close for {symbol} on or before {day}")
    close, close_day = found
    gap = (date_type.fromisoformat(day) - date_type.fromisoformat(close_day)).days
    from tradingagents.outcomes import valid_price
    if gap < 0 or gap > _MAX_CLOSE_GAP_DAYS or not valid_price(close):
        raise LookupError(f"newest close for {symbol} is from {close_day}, {gap} days before {day}")
    return float(close), close_day


def _pct_change(start: float, end: float) -> float:
    return round((end / start - 1) * 100, 2)


def record_due_outcomes(today: date_type | None = None, close_fn=_close_on_or_before) -> int:
    """Fill ``outcomes`` in every saved case for review dates that have passed.

    An outcome is the price change from the decision date to the review date,
    the benchmark's change over the same days, and the difference between
    them, with the dates of the closes used. A case that cannot be priced
    (unknown ticker, no data, or only a close from well before the date) is
    skipped, the reason is written into the case as ``outcome_problem``, and
    it is tried again next time; an outcome already recorded is never
    recomputed. Returns the number of outcomes written. Only one job runs at a
    time; a call made while another is running returns 0.
    """
    if not _outcome_lock.acquire(blocking=False):
        return 0
    try:
        day = today or date_type.today()
        return _score_new(day, close_fn) + _record_due_outcomes(day, close_fn)
    finally:
        _outcome_lock.release()


def _record_due_outcomes(today: date_type, close_fn) -> int:
    written = 0
    for path in sorted(CASES_DIR.glob("*.json")):
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
            # Legacy cases retain their original calendar and reference return.
            # Never count them as eligible in the prospective dashboard.
            if case.get("schema_version") == 2:
                continue
            if not isinstance(case.get("outcomes", {}), dict):
                continue
            for d in case.get("review_dates") or []:
                date_type.fromisoformat(d)
        except Exception as exc:  # noqa: BLE001 — one bad case must not stop the rest
            logger.warning("Outcome not recorded for %s: unreadable case (%s)", path.name, exc)
            continue
        outcomes = dict(case.get("outcomes") or {})
        due = [d for d in case.get("review_dates") or []
               if d not in outcomes and date_type.fromisoformat(d) < today]
        if not due:
            continue
        problem = None
        added = 0
        try:
            # The ticker goes into a cache file name and a vendor request.
            ticker = safe_ticker_component(case["ticker"])
            benchmark = _benchmark_for(ticker)
            start, start_day = _close_near(close_fn, ticker, case["date"])
            bench_start, _ = _close_near(close_fn, benchmark, case["date"])
            for review in due:
                try:
                    end, end_day = _close_near(close_fn, ticker, review)
                    bench_end, _ = _close_near(close_fn, benchmark, review)
                except LookupError as exc:
                    problem = str(exc)
                    continue
                ret, bench_ret = _pct_change(start, end), _pct_change(bench_start, bench_end)
                outcomes[review] = {
                    "decision_close": start,
                    "decision_close_date": start_day,
                    "review_close": end,
                    "review_close_date": end_day,
                    "return_pct": ret,
                    "benchmark": benchmark,
                    "benchmark_return_pct": bench_ret,
                    "excess_return_pct": round(ret - bench_ret, 2),
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                }
                added += 1
        except Exception as exc:  # noqa: BLE001 — one bad case must not stop the rest
            problem = str(exc) if isinstance(exc, LookupError) else "Price data unavailable"
        changed = bool(added)
        if added:
            case["outcomes"] = outcomes
        if problem:
            logger.warning("Outcome not recorded for %s: %s", path.name, problem)
            case["outcome_problem"] = {"date": today.isoformat(), "reason": problem}
            changed = True
        elif case.pop("outcome_problem", None) is not None:
            changed = True
        if changed:
            try:
                _write_json_atomically(path, case)
            except OSError as exc:
                logger.warning("Case %s not updated: %s", path.name, exc)
                continue
        written += added
    return written


def evaluate_run(run_id: str, ticker: str, date: str, analyst_review: str, final_decision_text: str,
                 rating: str | None = None, run: dict | None = None, context: dict | None = None) -> dict:
    """Persist every call, including failures. Only explicit eligibility can earn credit."""
    from tradingagents.agents.utils.rating import is_do_not_trade, parse_rating
    from tradingagents.outcomes import HORIZONS, benchmark_for, sector_for

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        raise ValueError("unsafe run identifier")
    _ensure_dirs()
    now = datetime.now(timezone.utc)
    ctx = context or {}
    text = final_decision_text or ""
    rating = rating or parse_rating(text)
    parsed = _extract_yaml(analyst_review or "")
    summary, errors, decision = (parsed.get(k) for k in ("run_summary", "errors", "decision"))
    from tradingagents.integrity import parse_audit
    valid = bool(parsed and parse_audit(analyst_review))
    summary = summary if isinstance(summary, dict) else {}
    errors = [e for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
    decision = decision if isinstance(decision, dict) else {}
    verdict = summary.get("overall_verdict", "unknown")
    quality = ctx.get("eligibility")
    allowed = quality == "eligible" or (isinstance(quality, dict) and quality.get("eligible") is True)
    do_not_trade = (is_do_not_trade(text) or quality == "blocked" or verdict == "do_not_trade" or ctx.get("do_not_trade") is True
                    or (isinstance(quality, dict) and quality.get("blocked") is True))
    record = {
        "run_id": run_id, "ticker": ticker, "date": date, "timestamp": now.isoformat(),
        "overall_verdict": verdict, "confidence_in_report": summary.get("confidence_in_report"),
        "confidence_in_recommendation": summary.get("confidence_in_recommendation"),
        "error_count": len(errors), "critical_count": sum(e.get("severity") == "critical" for e in errors),
        "errors": errors, "decision": decision,
    }
    eligible = bool(allowed and valid and verdict in ("clean", "minor_issues") and not do_not_trade
                    and not decision.get("required_before_upgrade")
                    and not record["critical_count"] and rating != "Unknown" and rating == parse_rating(text))
    trade_day = date_type.fromisoformat(date)
    benchmark = ctx.get("benchmark") or benchmark_for(ticker)
    case = {
        "schema_version": 2, "case_id": run_id, "ticker": ticker, "date": date, "rating": rating,
        "do_not_trade": do_not_trade, "eligible": eligible, "run": run or {}, "context": ctx,
        "critic_action": decision.get("original_action", ""),
        "required_before_upgrade": decision.get("required_before_upgrade", []),
        "review_dates": [(trade_day + timedelta(days=n)).isoformat() for n in HORIZONS],
        "outcomes": {}, "final_decision_text": text, "created_at": now.isoformat(), "benchmark": benchmark,
        "sector_benchmark": ctx.get("sector_benchmark") or sector_for(ctx.get("sector"), benchmark),
        "mode": "prospective" if trade_day == date_type.today() else "historical",
        "evaluation": record.copy(), "analyst_review": analyst_review,
    }
    case, created = _insert(case)
    _write_json_atomically(CASES_DIR / f"{run_id}.json", case)
    written = 0
    if created:
        with EVAL_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        for error in errors:
            if error.get("reusable_rule") is True:
                try:
                    written += _write_policy_candidate(error, run_id, ticker)
                except Exception:
                    logger.warning("Policy candidate not written for %s", run_id)
    return dict(case["evaluation"], case=case, primary=case["primary"], candidates_written=written)


# ── Policy management (used by API endpoints) ─────────────────────────────


def list_candidates() -> list[dict]:
    """Return all pending policy candidates."""
    _ensure_dirs()
    result = []
    for p in sorted(CANDIDATES_DIR.glob("*.yaml")):
        try:
            with p.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if data and data.get("status") == "pending":
                result.append(data)
        except Exception:
            continue
    return result


def list_approved() -> list[dict]:
    """Return all approved policies."""
    _ensure_dirs()
    result = []
    for p in sorted(POLICIES_DIR.glob("*.yaml")):
        try:
            with p.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if data:
                result.append(data)
        except Exception:
            continue
    return result


def _transition(policy_id: str, status: str) -> bool:
    if not _valid_policy_id(policy_id) or not CANDIDATES_DIR.exists():
        return False
    src = CANDIDATES_DIR / f"{policy_id}.yaml"
    dst = POLICIES_DIR / f"{policy_id}.yaml"
    try:
        from contextlib import closing
        with closing(sqlite3.connect(CANDIDATES_DIR / ".transitions.sqlite3", timeout=10)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            if not src.is_file() or src.is_symlink() or dst.exists():
                return False
            data = yaml.safe_load(src.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("policy_id") != policy_id or data.get("status") != "pending":
                return False
            data["status"] = status
            data[status + "_at"] = datetime.now(timezone.utc).isoformat()
            target = dst if status == "approved" else src
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(uuid.uuid4().hex + ".tmp")
            tmp.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            os.replace(tmp, target)
            if target != src:
                src.unlink()
            return True
    except (OSError, yaml.YAMLError, sqlite3.Error):
        logger.warning("Policy transition failed for %s", policy_id)
        return False


def approve_candidate(policy_id: str) -> bool:
    return _transition(policy_id, "approved")


def reject_candidate(policy_id: str) -> bool:
    return _transition(policy_id, "rejected")


def list_evaluations(limit: int = 20) -> list[dict]:
    """Return the most recent evaluation log entries (newest first)."""
    if not EVAL_LOG.exists():
        return []
    try:
        lines = EVAL_LOG.read_text(encoding="utf-8").strip().splitlines()
        records = []
        for line in lines:
            try:
                records.append(json.loads(line))
            except Exception:
                continue
        return list(reversed(records))[:limit]
    except Exception:
        return []
