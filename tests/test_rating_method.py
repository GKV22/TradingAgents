import pytest

from tests.test_phase3_valuation import sample
from tradingagents.dataflows.valuation import SPLIT_REASON as SPLIT, base_metric, select, value
from tradingagents.validation import assess, hurdle_met, rate, screen


def scenarios(method, basis, metric, multiples, weights=(25, 50, 25)):
    cases = {n: {"metric": metric, "multiple": m, "weight_pct": w, "source": "10-Q", "rationale": "r"}
             for n, m, w in zip(("bear", "base", "bull"), multiples, weights, strict=True)}
    return {"method": method, "basis": basis, "currency": "USD", "period_end": "2025-12-31",
            "horizon_months": 12, "selection_reason": "r", **cases}


BANK = {"price": 40, "currency": "USD", "industry": "Banks - Regional", "metrics": {},
        "tangible_book_per_share": 20.0, "period_end": "2025-12-31"}


def test_a_data_dispute_blocks_trading_but_not_the_upside():
    state, _ = sample()
    state["facts"]["blocked"] = True
    report = assess(state)
    assert report["blocked"] and report["expected_pct"] == 23


def test_bank_upside_needs_no_capital_ratio_but_trading_does():
    model = scenarios("price_tangible_book", "tangible_book_per_share", 20.0, (1.5, 2.1, 2.7))
    assert value(model, BANK)["expected_pct"] == 5
    state, _ = sample()
    state["facts"].update(BANK)
    state["decision_data"].update(valuation=model, rating="Hold")
    report = assess(state)
    assert report["expected_pct"] == 5
    for field in ("tangible_book", "capital_ratio", "rote"):
        assert f"Missing or invalid {field}" in report["reasons"]


EV_FACTS = {"price": 100, "currency": "USD", "sector": "Industrials", "industry": "Tools",
            "metrics": {"ebitda": 5e8}, "cash": 1.2e8, "investments": None,
            "debt": 6e7, "preferred": None, "minority": 3e7, "shares": 1e8, "diluted_shares": None,
            "period_end": "2025-12-31"}
EV_MODEL = scenarios("ev_ebitda", "ebitda", 5e8, (15, 20, 25))
ASSUMED = ["excess cash (all cash and short-term investments)", "short-term investments",
           "preferred stock", "diluted share count (ordinary shares used)"]


def ev_state(**facts):
    state, config = sample()
    state["facts"].update({**EV_FACTS, **facts})
    state["decision_data"]["valuation"] = EV_MODEL
    return state, config


def test_unreported_claims_are_assumed_listed_and_block_trading():
    out = value(EV_MODEL, EV_FACTS)
    assert out["targets"]["base"] == 100.3
    assert out["assumed"] == ASSUMED
    state, _ = ev_state()
    report = assess(state)
    assert report["blocked"]
    for item in ASSUMED:
        assert f"Not reported, assumed for the arithmetic: {item}" in report["reasons"]


def test_assumptions_are_listed_even_when_a_later_check_raises():
    state, _ = ev_state()
    state["decision_data"]["valuation"] = {**EV_MODEL, "period_end": "2024-12-31"}
    report = assess(state)
    assert report["blocked"] and report["expected_pct"] is not None
    assert "Not reported, assumed for the arithmetic: preferred stock" in report["reasons"]


def test_diluted_shares_fall_back_to_yahoos_figure_first():
    sources = {"Yahoo Finance": {"diluted_shares": 1.2e8}}
    out = value(EV_MODEL, {**EV_FACTS, "sources": sources})
    assert out["assumed"][-1] == "diluted share count (Yahoo's figure, not reconciled)"
    assert out["targets"]["base"] == 83.58333333333333
    for bad in (None, "x", {"Yahoo Finance": None}, {"Yahoo Finance": {"diluted_shares": -1}}):
        out = value(EV_MODEL, {**EV_FACTS, "sources": bad})
        assert out["assumed"][-1] == "diluted share count (ordinary shares used)"


def test_a_programming_error_is_logged_and_reported_by_type(monkeypatch, caplog):
    import tradingagents.dataflows.valuation as val
    def boom(*a):
        raise RuntimeError("bug")
    monkeypatch.setattr(val, "calculate", boom)
    out = value(EV_MODEL, EV_FACTS)
    assert out["unchecked_reason"] == "Valuation failed (RuntimeError)"
    assert "RuntimeError" in caplog.text


def review(state, config, **evidence):
    check = config["valuation_reviews"]["ABC"][state["facts"]["as_of"]]
    check["evidence"] = evidence
    check["source"] = "Filing"
    return config


def test_a_supplement_that_fixes_the_inputs_drops_the_old_failure():
    state, config = ev_state(debt=None)
    assert assess(state)["available"] is False
    report = assess(state, review(state, config, debt=6e7))
    assert report["available"] is True and "unchecked_reason" not in report
    assert report["expected_pct"] is not None


def test_a_supplement_that_breaks_the_inputs_drops_the_old_upside():
    state, config = ev_state()
    assert assess(state)["available"] is True
    report = assess(state, review(state, config, preferred=-5.0))
    assert report["available"] is False and report["unchecked_reason"]
    assert report["expected_pct"] is None and report["targets"] == {}
    for key in ("near_price", "assumed", "bear_pct"):
        assert key not in report


def test_a_reviewers_excess_cash_is_not_assumed_and_never_conflicts():
    state, config = ev_state(preferred=0, minority=0, diluted_shares=1e8)
    plain = assess(state)
    assert "Not reported, assumed for the arithmetic: excess cash (all cash and short-term investments)" \
        in plain["reasons"]
    out = assess(state, review(state, config, excess_cash=1.0e8))
    assert not any("excess cash" in r or "Conflicting" in r for r in out["reasons"])
    assert out["assumed"] == []


def test_no_upside_gives_a_reason_and_never_raises():
    facts = sample()[0]["facts"]
    model = sample()[0]["decision_data"]["valuation"]
    for m, f, kind in ((None, facts, "stock"), (model, {}, "stock"), (model, facts, "crypto"),
                       ({**model, "currency": "EUR"}, facts, "stock"),
                       ({**model, "horizon_months": 6}, facts, "stock"),
                       ({**model, "base": None}, facts, "stock")):
        out = value(m, f, kind)
        assert out["available"] is False and out["unchecked_reason"]


def test_restated_price_is_noticed():
    facts = sample()[0]["facts"]
    assert value(scenarios("forward_pe", "forward_eps", 5.5, (14, 18.5, 23)), facts)["near_price"]
    assert not value(scenarios("forward_pe", "forward_eps", 5.5, (14, 22, 26)), facts)["near_price"]


def test_base_metric_is_unrounded():
    assert base_metric({"metrics": {"forward_eps": 5.02811}}, "forward_eps") == 5.02811
    assert base_metric(BANK, "tangible_book_per_share") == 20.0
    assert base_metric(BANK, "next_dividend_per_share") is None




def test_a_split_after_the_period_refuses_share_count_bases_but_not_forward_eps():
    facts = {"price": 100, "currency": "USD", "sector": "Industrials", "industry": "Tools",
             "metrics": {"ebitda": 5e8}, "excess_cash": 1.2e8, "debt": 6e7, "preferred": 0,
             "minority": 3e7, "diluted_shares": 1e8, "period_end": "2025-12-31",
             "reasons": [SPLIT]}
    out = value(scenarios("ev_ebitda", "ebitda", 5e8, (15, 20, 25)), facts)
    assert out["available"] is False and "split" in out["unchecked_reason"]
    assert value(scenarios("ev_ebitda", "ebitda", 5e8, (15, 20, 25)), {**facts, "reasons": []})["available"]
    eps = sample()[0]["facts"]
    out = value(sample()[0]["decision_data"]["valuation"], {**eps, "reasons": [SPLIT]})
    assert out["available"] is True and out["expected_pct"] == 23


def test_malformed_model_output_never_raises():
    facts = sample()[0]["facts"]
    good = sample()[0]["decision_data"]["valuation"]
    bad_cases = [
        "text", 5, [], {"method": None}, {**good, "bear": None}, {**good, "bear": "x"},
        {**good, "base": {**good["base"], "metric": "5.5"}},
        {**good, "base": {**good["base"], "multiple": None}},
        {**good, "base": {**good["base"], "weight_pct": 60}},
        {**good, "base": {**good["base"], "weight_pct": None}},
        {**good, "basis": None}, {**good, "method": ["x"]},
        {k: v for k, v in good.items() if k != "bull"},
    ]
    for m in bad_cases:
        out = value(m, facts)
        assert out["available"] is False and out["unchecked_reason"], m
    assert value(good, "not facts")["available"] is False


def test_an_asset_manager_is_rated_but_never_cleared():
    state, config = sample()
    state["facts"].update(sector="Financial Services", industry="Asset Management")
    assert select(state["facts"])["rating_only"] == (
        "Valuation method not cleared for trading: fee business")
    report = assess(state, config)
    assert report["reasons"] == ["Valuation method not cleared for trading: fee business"]
    assert report["expected_pct"] == 23


def test_withheld_trailing_eps_is_rated_but_never_cleared():
    state, config = sample()
    state["facts"]["metrics"] = {"eps": None, "forward_eps": 5.5}
    assert select(state["facts"])["rating_only"] == (
        "Valuation method not cleared for trading: trailing EPS unverified")
    report = assess(state, config)
    assert report["reasons"] == ["Valuation method not cleared for trading: trailing EPS unverified"]
    assert report["expected_pct"] == 23


def test_pr14_methods_are_not_marked():
    assert "rating_only" not in select(sample()[0]["facts"])
    assert "rating_only" not in select(BANK)


@pytest.mark.parametrize("ret,ratio,evidence,rating", [
    (15, 2, 0, "Buy"), (15, 1.99, 0, "Overweight"), (45, None, 0, "Buy"),
    (14.99, 3, 0, "Overweight"), (10, 1, 0, "Overweight"), (9.99, 9, 0, "Hold"), (0, 1, 0, "Hold"),
    (-.01, 1, 0, "Underweight"), (-10, 1, 0, "Underweight"), (-10.01, 1, 0, "Sell"),
    (12, 2.5, 1, "Buy"), (12, 1.5, 1, "Overweight"), (16, 1.5, 1, "Overweight"),
    (16, 3, 1, "Buy"), (16, 3, -1, "Overweight"), (5, 1, 1, "Overweight"), (-2.7, 1, 1, "Hold"),
    (-19.4, .2, -1, "Sell"), (-19.4, .2, 1, "Underweight"), (5, 1, 2, "Overweight")])
def test_rating_table(ret, ratio, evidence, rating):
    assert screen(ret, ratio, evidence) == rating


def _pr14_allowed(ret, ratio, approved):
    """Frozen copy of when PR #14 gave a rating at all. Do not update it to match new code."""
    if ret >= 15:
        return ratio is not None and ratio >= 2
    return approved if ret >= 10 else True


def test_trading_hurdle_is_exactly_pr14s():
    for ret in (-30, -10, -1, 0, 9.9, 10, 14.9, 15, 24, 60):
        for ratio in (None, 0, 1.99, 2, 5):
            for approved in (False, True):
                assert hurdle_met(ret, ratio, approved) == _pr14_allowed(ret, ratio, approved)


def test_a_weak_reward_is_rated_but_never_cleared():
    state, config = sample()
    state["decision_data"]["valuation"] = scenarios("forward_pe", "forward_eps", 5.5, (12, 23, 27))
    for name in ("bear", "base", "bull"):
        state["decision_data"]["valuation"][name]["source"] = "Synthetic FY25 guidance"
    config["valuation_reviews"]["ABC"]["2026-03-02"]["risk_approved"] = True
    state["decision_data"]["rating"] = "Overweight"
    report = assess(state, config)
    assert report["expected_pct"] >= 15 and report["reward_risk"] < 2
    assert report["suggested_rating"] == "Overweight"
    assert "Risk hurdle unmet or independent risk approval missing" in report["reasons"]


def test_evidence_cannot_make_a_stock_tradable():
    state, config = sample()
    model = scenarios("forward_pe", "forward_eps", 5.5, (18, 20.5, 23.5))      # +13.4%, better than 2 to 1
    for name in ("bear", "base", "bull"):
        model[name]["source"] = "Synthetic FY25 guidance"
    config["valuation_reviews"]["ABC"]["2026-03-02"]["risk_approved"] = True
    state["facts"]["evidence"] = {"step": 1}
    state["decision_data"].update(valuation=model, rating="Buy", entry_status="ready", entry_price=100.0,
                                  stop_loss=90.0, invalidation="Loss of support")
    report = assess(state, config)
    assert report["suggested_rating"] == "Buy"
    assert report["reasons"] == ["Proposed entry fails the rating hurdle"]


def test_bad_news_does_not_lower_the_entry_bar():
    state, config = sample()                                    # +23% at 100, so it starts as Buy
    config["valuation_reviews"]["ABC"]["2026-03-02"]["risk_approved"] = True
    state["facts"]["evidence"] = {"step": -1}
    state["decision_data"].update(rating="Overweight", entry_status="ready", entry_price=108.0,
                                  stop_loss=97.0, invalidation="Loss of support")
    assert assess(state, config)["reasons"] == ["Proposed entry fails the rating hurdle"]


def test_evidence_moves_the_rating():
    state, config = sample()
    state["facts"]["evidence"] = {"step": -1}
    report = assess(state, config)
    assert (report["start_rating"], report["evidence_step"], report["suggested_rating"]) == (
        "Buy", -1, "Overweight")
    assert "Manager rating differs from the pilot screen" in report["reasons"]


def test_a_hidden_disagreement_still_blocks():
    state, config = sample()
    state["decision_data"].update(manager_rating="Hold")
    assert "Manager rating differs from the pilot screen" in assess(state, config)["reasons"]
    state, config = sample()
    state["decision_data"].update(manager_price_target=222.0)
    assert "Manager target differs from calculated value" in assess(state, config)["reasons"]


def test_a_rating_moved_by_evidence_is_never_cleared():
    # The manager agrees with the evidence-adjusted rating; PR #14 had no evidence step and would
    # have blocked that rating, so the stock may be rated but must not clear.
    state, config = sample()
    config["valuation_reviews"]["ABC"]["2026-03-02"]["risk_approved"] = True
    state["facts"]["evidence"] = {"step": -1}
    state["decision_data"]["rating"] = "Overweight"
    report = assess(state, config)
    assert report["suggested_rating"] == "Overweight" and report["blocked"]


@pytest.mark.parametrize("step", [2, -2, 1.0, True, "1", None, [1]])
def test_a_malformed_evidence_step_counts_as_zero(step):
    state, _ = sample()
    state["facts"]["evidence"] = {"step": step}
    out = rate(state["decision_data"]["valuation"], state["facts"])
    assert out["evidence_step"] == 0 and out["suggested_rating"] == out["start_rating"] == "Buy"


def test_rate_never_raises_and_reports_the_step_without_an_upside():
    out = rate({}, {"evidence": {"step": -1}})
    assert not out["available"] and out["start_rating"] is None
    assert out["suggested_rating"] is None and out["evidence_step"] == -1
    assert rate(None, None)["suggested_rating"] is None


@pytest.mark.parametrize("profile", [5, ["bank"], {"x": 1}, True, 1.5])
def test_a_truthy_non_text_profile_gets_no_method(profile):
    assert select({"industry": "Steel", "business_profile": profile}) == {}
    assert select({"industry": "Software", "business_profile": profile}) == {}


@pytest.mark.parametrize("profile", [[], {}, 0, None])
def test_a_falsy_profile_is_detected_as_if_absent(profile):
    assert select({"industry": "Steel", "business_profile": profile})["method"] == "normalized_pe"


def test_industry_overrides_still_beat_a_non_text_profile():
    assert select({"industry": "Banks - Regional", "business_profile": 5})["profile"] == "bank"
    assert select({"industry": "REIT - Retail", "business_profile": ["x"]})["profile"] == "reit"
