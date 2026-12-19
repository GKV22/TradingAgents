from datetime import date

import pytest

from tests.test_phase3_valuation import sample
from tradingagents.outcomes import _window
from tradingagents.validation import assess


def test_entry_recomputed_separately():
    state, config = sample()
    state["decision_data"].update(entry_status="ready", entry_price=150, stop_loss=140,
                                  invalidation="Loss of support")
    result = assess(state, config)
    assert result["blocked"]
    assert result["entry_expected_pct"] == -18
    assert result["expected_pct"] == 23


@pytest.mark.parametrize("tamper", ["source", "basis", "period", "reviewer"])
def test_reciprocal_multiple_cannot_disguise_unsupported_inputs(tamper):
    state, config = sample()
    check = config["valuation_reviews"]["ABC"]["2026-03-02"]
    base = state["decision_data"]["valuation"]["base"]
    if tamper == "basis":
        base.update(metric=11, multiple=11)
    elif tamper == "source":
        base["source"] = "unregistered"
    elif tamper == "period":
        check["period_end"] = "2024-12-31"
    else:
        check.pop("reviewer")
    result = assess(state, config)
    assert result["blocked"] and result["weighted_value"] == 123


def test_no_fill_or_shifted_entry():
    prices = {"ABC": {date(2024, 1, d): 100 + (d - 8) * 10 for d in range(8, 13)},
              "SPY": {date(2024, 1, d): 100 for d in range(8, 13)}}
    case = {"date": "2024-01-07", "ticker": "ABC", "benchmark": "SPY", "eligible": True,
            "rating": "Buy", "context": {"entry_price": 150, "cost_bps": 10}}
    outcome = _window(case, "2024-01-12", prices)
    assert outcome["return_pct"] == 40 and outcome["net_return_pct"] is None
    del prices["ABC"][date(2024, 1, 8)]
    with pytest.raises(LookupError, match="unmatched"):
        _window(case, "2024-01-12", prices)
