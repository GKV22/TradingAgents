"""Saved cases get an outcome once a review date has passed.

Until now ``outcomes`` was written empty and never filled, so nothing recorded
whether a call made or lost money.
"""

import json
from datetime import date

import pytest

import web.evaluator as ev

PRICES = {
    ("ABC", "2026-10-08"): 100.0, ("ABC", "2026-11-07"): 110.0,
    ("SPY", "2026-10-08"): 500.0, ("SPY", "2026-11-07"): 510.0,
}


def closes(symbol, day):
    return PRICES.get((symbol, day))


@pytest.fixture
def cases_dir(tmp_path, monkeypatch):
    d = tmp_path / "cases"
    d.mkdir()
    monkeypatch.setattr(ev, "CASES_DIR", d)
    return d


def _case(d, case_id, ticker="ABC", day="2026-10-08", outcomes=None):
    case = {"case_id": case_id, "ticker": ticker, "date": day, "original_action": "BUY",
            "review_dates": ["2026-11-07", "2027-01-06", "2027-10-08"],
            "outcomes": outcomes or {}, "final_decision_text": "Rating: Buy"}
    (d / f"{case_id}.json").write_text(json.dumps(case), encoding="utf-8")


def _outcomes(d, case_id):
    return json.loads((d / f"{case_id}.json").read_text(encoding="utf-8"))["outcomes"]


def test_due_review_date_gets_return_benchmark_and_excess(cases_dir):
    _case(cases_dir, "c1")
    assert ev.record_due_outcomes(today=date(2026, 12, 14), close_fn=closes) == 1
    out = _outcomes(cases_dir, "c1")
    assert list(out) == ["2026-11-07"]            # the 90- and 365-day dates are not due yet
    o = out["2026-11-07"]
    assert (o["decision_close"], o["review_close"]) == (100.0, 110.0)
    assert o["return_pct"] == pytest.approx(10.0)
    assert o["benchmark"] == "SPY"
    assert o["benchmark_return_pct"] == pytest.approx(2.0)
    assert o["excess_return_pct"] == pytest.approx(8.0)


def test_recorded_outcome_is_left_alone(cases_dir):
    _case(cases_dir, "c1")
    ev.record_due_outcomes(today=date(2026, 12, 14), close_fn=closes)
    calls = []
    assert ev.record_due_outcomes(today=date(2026, 12, 14),
                                  close_fn=lambda s, d: calls.append((s, d))) == 0
    assert calls == []
    assert _outcomes(cases_dir, "c1")["2026-11-07"]["return_pct"] == pytest.approx(10.0)


def test_review_date_is_due_only_after_it_has_passed(cases_dir):
    _case(cases_dir, "c1")
    assert ev.record_due_outcomes(today=date(2026, 11, 7), close_fn=closes) == 0
    assert _outcomes(cases_dir, "c1") == {}


def test_case_without_prices_is_skipped_and_the_rest_still_recorded(cases_dir):
    def flaky(symbol, day):
        if symbol == "BOOM":
            raise RuntimeError("network down")
        return closes(symbol, day)

    _case(cases_dir, "a-none", ticker="NOPE")
    _case(cases_dir, "b-raise", ticker="BOOM")
    _case(cases_dir, "c-good")
    (cases_dir / "d-broken.json").write_text("not json", encoding="utf-8")
    assert ev.record_due_outcomes(today=date(2026, 12, 14), close_fn=flaky) == 1
    assert _outcomes(cases_dir, "a-none") == {} and _outcomes(cases_dir, "b-raise") == {}
    assert "2026-11-07" in _outcomes(cases_dir, "c-good")


def test_ticker_is_validated_before_any_price_lookup(cases_dir):
    asked = []
    _case(cases_dir, "c1", ticker="../../etc/passwd")
    ev.record_due_outcomes(today=date(2026, 12, 14),
                           close_fn=lambda s, d: asked.append(s) or 1.0)
    assert asked == []


def test_other_case_fields_are_kept(cases_dir):
    _case(cases_dir, "c1")
    ev.record_due_outcomes(today=date(2026, 12, 14), close_fn=closes)
    case = json.loads((cases_dir / "c1.json").read_text(encoding="utf-8"))
    assert case["final_decision_text"] == "Rating: Buy" and case["original_action"] == "BUY"
    assert case["review_dates"] == ["2026-11-07", "2027-01-06", "2027-10-08"]


def test_regional_benchmark_follows_the_configured_suffix_map():
    assert ev._benchmark_for("ABC") == "SPY"
    assert ev._benchmark_for("7203.T") == "^N225"


@pytest.fixture
def memory_dirs(tmp_path, monkeypatch):
    for name in ("CANDIDATES_DIR", "POLICIES_DIR", "CASES_DIR"):
        (tmp_path / name.lower()).mkdir()
        monkeypatch.setattr(ev, name, tmp_path / name.lower())
    monkeypatch.setattr(ev, "POLICY_MEMORY_DIR", tmp_path)
    monkeypatch.setattr(ev, "EVAL_LOG", tmp_path / "evaluation_log.jsonl")
    return tmp_path


def test_each_evaluated_run_records_outcomes_that_have_come_due(memory_dirs, monkeypatch):
    called = []
    monkeypatch.setattr(ev, "record_due_outcomes", lambda: called.append(1) or 0)
    ev.evaluate_run("run1", "ABC", "2026-12-14", "no yaml here", "Rating: Buy")
    assert called == [1]


def test_outcome_failure_does_not_break_the_run_evaluation(memory_dirs, monkeypatch):
    def boom():
        raise RuntimeError("yahoo down")

    monkeypatch.setattr(ev, "record_due_outcomes", boom)
    record = ev.evaluate_run("run1", "ABC", "2026-12-14", "no yaml here", "Rating: Buy")
    assert record["run_id"] == "run1"
    assert (memory_dirs / "cases_dir" / "run1.json").exists()
