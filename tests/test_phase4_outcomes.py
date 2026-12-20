"""Offline ledger, sequencing, outcome and concurrency regressions."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

import tradingagents.evaluator as ev
from tradingagents.agents.utils.memory import TradingMemoryLog

CLEAN = """```yaml
run_summary: {overall_verdict: clean}
errors: []
decision: {original_action: BUY}
```"""


def quote(symbol, day):
    d = date.fromisoformat(day)
    if d.weekday() >= 5:
        return None
    if symbol == "ABC":
        price = 100 if day <= "2024-01-05" else 120 if day < "2024-01-12" else 132
    else:
        price = 100 if day < "2024-01-12" else {"SPY": 105, "XLK": 103}[symbol]
    return price, day


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        dsn = os.environ.get("TRADINGAGENTS_TEST_POSTGRES", "")
        if dsn:
            import uuid

            import psycopg
            from psycopg import sql

            schema = "pilot_" + uuid.uuid4().hex
            conn = psycopg.connect(dsn, autocommit=True)
            self.addCleanup(conn.close)
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            self.addCleanup(conn.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            dsn = psycopg.conninfo.make_conninfo(dsn, options=f"-c search_path={schema}")
        self.memory = TradingMemoryLog({"memory_log_path": str(root / "memory.md")})
        for change in (patch.dict(os.environ, TRADINGAGENTS_POSTGRES_DSN=dsn),
                       patch.multiple(ev, CASES_DIR=root / "cases", CANDIDATES_DIR=root / "candidates",
                                      POLICIES_DIR=root / "policies", POLICY_MEMORY_DIR=root,
                                      EVAL_LOG=root / "history.jsonl")):
            change.start()
            self.addCleanup(change.stop)

    def save(self, name="abc", text="Rating: Buy", review=CLEAN, **overrides):
        context = {"eligibility": "eligible", "sector": "Technology", "confidence": "high",
                       "benchmark": "SPY", "cost_bps": 10, "agent_ratings": {"analyst": "Sell"},
                       "target": 130, "stop": 110, "level_basis": "adjusted_close", "fill_convention": "next_matched_close"}
        context.update(overrides)
        return ev.evaluate_run(name, "ABC", "2024-01-06", review, text, context=context)

    def read(self, name="abc"):
        return json.loads((ev.CASES_DIR / f"{name}.json").read_text())

    def test_method_checked_ratings_are_scored_apart(self):
        self.save("ok")
        self.save("blocked1", eligibility="blocked", rating_basis="method")
        self.save("blocked2", eligibility="blocked", rating_basis="method")    # same stock and day
        self.save("unchecked", eligibility="blocked", rating_basis="unchecked")
        ev.record_due_outcomes(date(2024, 1, 14), quote)
        result = ev.performance(7, "historical")
        self.assertEqual((result["scored"], result["overall"]["n"]), (1, 1))
        checked = result["method_checked"]
        self.assertEqual((checked["total"], checked["scored"]), (1, 1))
        self.assertEqual(checked["by_rating"]["Buy"]["hit_rate_pct"], 100)
        self.assertIsNone(checked["overall"]["net_return_pct"])

    def test_method_checked_cases_leave_existing_keys_unchanged(self):
        self.save("ok")
        self.save("old", eligibility="blocked")
        ev.record_due_outcomes(date(2024, 1, 14), quote)
        before = ev.performance(7, "historical")
        self.save("blocked1", eligibility="blocked", rating_basis="method")
        ev.record_due_outcomes(date(2024, 1, 14), quote)
        after = ev.performance(7, "historical")
        self.assertEqual(before["method_checked"]["total"], 0)
        self.assertEqual(after["method_checked"]["total"], 1)
        strip = lambda r: {k: v for k, v in r.items() if k != "method_checked"}  # noqa: E731
        # Only the sample size moves, and coverage with it. Nothing else may.
        moved = {"total": before["total"] + 1, "blocked": before["blocked"] + 1,
                 "coverage_pct": round(100 * after["scored"] / after["total"], 2)}
        self.assertEqual(strip(before) | moved, strip(after))

    def test_weekend_return_uses_matched_monday_entry(self):
        self.save()
        self.assertEqual(ev.record_due_outcomes(date(2024, 1, 14), quote), 1)
        outcome = self.read()["outcomes"]["2024-01-13"]
        self.assertEqual(outcome["decision_close_date"], "2024-01-05")
        self.assertEqual(outcome["entry_close_date"], "2024-01-08")
        self.assertEqual(outcome["review_close_date"], "2024-01-12")
        self.assertEqual(outcome["return_pct"], 10)
        self.assertEqual(outcome["excess_return_pct"], 5)
        self.assertEqual(outcome["net_excess_pct"], 4.9)
        self.assertEqual(outcome["sector_excess_pct"], 7)
        self.assertEqual(outcome["target_date"], "2024-01-12")
        self.assertEqual(ev.record_due_outcomes(date(2024, 1, 14), quote), 0)
        self.assertEqual(len(self.read()["review_dates"]), 5)
        self.assertEqual(ev.performance(7)["total"], 0)
        result = ev.performance(7, "historical")
        self.assertEqual(result["by_agent"]["analyst"]["hit_rate_pct"], 0)
        self.assertEqual(result["by_rating"]["Buy"]["hit_rate_pct"], 100)
        self.assertEqual(result["by_confidence"]["high"]["n"], 1)

    def test_retries_do_not_replace_eligibility_or_outcomes(self):
        self.assertFalse(self.save("bad", review="```yaml\n[broken]\n```")["primary"])
        self.assertFalse(self.save("restricted", text="Rating: Buy\n**DO NOT TRADE**: No earnings")["primary"])
        self.assertFalse(self.save("reject", review=CLEAN.replace("clean", "do_not_trade"))["primary"])
        self.assertTrue(self.save()["primary"])
        self.assertFalse(self.save("repeat")["primary"])
        ev.record_due_outcomes(date(2024, 1, 14), quote)
        self.assertTrue(self.save()["case"]["outcomes"])
        with self.assertRaises(ValueError):
            self.save(text="Rating: Sell")
        metrics = ev.performance(7, "historical")
        self.assertEqual((metrics["total"], metrics["blocked"], metrics["repeats"], metrics["scored"]),
                         (5, 3, 1, 1))
        self.assertEqual(metrics["coverage_pct"], 20)
        with self.assertRaises(ValueError):
            self.save("../escape")

    def test_missing_session_is_retryable_and_conditional_call_not_booked(self):
        self.save(entry_trigger="Wait for the filing")
        self.assertEqual(ev.record_due_outcomes(date(2024, 1, 14),
                         lambda s, d: None if s == "SPY" else quote(s, d)), 0)
        self.assertIn("outcome_problem", self.read())
        self.assertEqual(ev.record_due_outcomes(date(2024, 1, 14), quote), 1)
        self.assertIsNone(self.read()["outcomes"]["2024-01-13"]["net_return_pct"])
        self.assertNotIn("outcome_problem", self.read())

    def test_concurrent_writers_and_single_primary(self):
        def worker(i):
            TradingMemoryLog({"memory_log_path": str(self.root / "memory.md")}).store_decision(
                f"T{i}", "2024-01-06", "Rating: Buy")
            return self.save(f"r{i}")["primary"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(worker, range(16))), 1)
        self.assertEqual(len(self.memory.load_entries()), 16)
        self.assertEqual(ev.performance(7, "historical")["total"], 16)

    def test_memory_knows_the_actual_day_and_result(self):
        self.save()
        self.memory.store_decision("ABC", "2024-01-06", "Rating: Buy")
        self.assertEqual(ev.record_due_outcomes(date(2024, 2, 6), quote), 2)
        self.assertEqual(ev.sync_memory(self.memory), 1)
        self.assertEqual(ev.sync_memory(self.memory), 0)
        obs = self.memory.load_entries()[0]
        self.assertEqual(obs["raw"], "+10.0%")
        self.assertEqual(obs["alpha"], "+5.0%")
        self.assertEqual(self.memory.get_past_context("ABC", before=obs["known_at"]), "")
        self.assertIn("No inference", self.memory.get_past_context("ABC"))
