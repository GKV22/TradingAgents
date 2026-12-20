import json
import unittest

from tradingagents.agents.schemas import PortfolioDecision
from tradingagents.dataflows.valuation import independent_value, select, target
from tradingagents.validation import assess, screen


def sample():
    def case(metric, multiple, weight):
        return {"metric": metric, "multiple": multiple, "weight_pct": weight,
                    "source": "Synthetic FY25 guidance", "rationale": "Sensitivity around guidance"}

    model = {"method": "forward_pe", "basis": "forward_eps", "currency": "USD",
                 "period_end": "2025-12-31", "horizon_months": 12, "selection_reason": "Positive EPS",
                 "bear": case(4.5, 18, 25), "base": case(5.5, 22, 50), "bull": case(6.5, 26, 25)}
    decision = PortfolioDecision(rating="Buy", executive_summary="Pilot",
                                 investment_thesis="Research", valuation=model)
    facts = {"ticker": "ABC", "price": 100, "price_date": "2026-03-02", "as_of": "2026-03-02",
                 "metrics": {"eps": 5, "forward_eps": 5.5}, "period_end": "2025-12-31",
                 "currency": "USD", "blocked": False}
    review = {"method": "discounted cash flow", "as_of": facts["as_of"], "source": "Test projections",
                  "horizon_months": 12, "currency": "USD",
                  "inputs": {"fcfe_per_share": [12.3], "discount_rate": .10, "terminal_growth": 0}}
    review.update(reviewer="Synthetic test reviewer", period_end=model["period_end"],
                  scenario_sources={k: model[k]["source"] for k in ("bear", "base", "bull")})
    return {"facts": facts, "company_of_interest": "ABC", "trade_date": facts["as_of"],
                "decision_data": decision.model_dump(mode="json")}, {
                    "valuation_reviews": {"ABC": {facts["as_of"]: review}}}


class ValuationTests(unittest.TestCase):
    def test_pilot(self):
        state, config = sample()
        report = assess(state, config)
        self.assertFalse(report["blocked"], report["reasons"])
        self.assertEqual(report["targets"], {"bear": 81, "base": 121, "bull": 169})
        self.assertEqual(report["weighted_value"], 123)
        self.assertEqual(report["expected_pct"], 23)
        self.assertEqual(report["bear_pct"], -19)
        self.assertAlmostEqual(report["reward_risk"], 69 / 19)
        self.assertTrue(report["buy_test"])
        self.assertEqual(report["cross_check_value"], 123)
        json.dumps(report, allow_nan=False)

    def test_independent_review(self):
        state, config = sample()
        self.assertTrue(assess(state)["blocked"])
        check = config["valuation_reviews"]["ABC"]["2026-03-02"]
        check["inputs"]["fcfe_per_share"] = [6]
        self.assertTrue(assess(state, config)["blocked"])
        check["inputs"]["fcfe_per_share"] = [12.3]
        check["as_of"] = "2026-03-03"
        self.assertTrue(assess(state, config)["blocked"])

    def test_unit_bases(self):
        facts = {"diluted_shares": 100_000_000, "excess_cash": 120_000_000, "debt": 60_000_000,
                     "preferred": 30_000_000, "minority": 30_000_000}
        for method, basis, metric in (("forward_pe", "forward_eps", 5),
                                      ("forward_pe", "common_earnings", 500_000_000),
                                      ("ev_ebitda", "ebitda", 500_000_000),
                                      ("ev_revenue", "revenue", 500_000_000)):
            self.assertEqual(target(method, basis, {"metric": metric, "multiple": 20}, facts), 100)
        self.assertEqual(target("dividend_discount", "next_dividend_per_share",
                                {"metric": 5, "growth_rate": .03, "discount_rate": .08}, facts), 100)
        del facts["minority"]
        with self.assertRaises(ValueError):
            target("ev_ebitda", "ebitda", {"metric": 100, "multiple": 20}, facts)

    def test_restrictions(self):
        for key, value in (("currency", "EUR"), ("period_end", "2027-03-31"),
                           ("method", "ev_ebitda"), ("basis", "ebitda"),
                           ("horizon_months", 6), ("base", None)):
            state, config = sample()
            state["decision_data"]["valuation"][key] = value
            self.assertTrue(assess(state, config)["blocked"], key)
        for key, value in (("weight_pct", -1), ("weight_pct", 24), ("source", ""),
                           ("multiple", 0), ("metric", float("nan")), ("metric", True)):
            state, config = sample()
            state["decision_data"]["valuation"]["bear"][key] = value
            self.assertTrue(assess(state, config)["blocked"], key)
        for key, value in (("rating", "Hold"), ("do_not_trade", True), ("price_target", 222),
                           ("position_size_pct", 102), ("entry_status", "ready")):
            state, config = sample()
            state["decision_data"][key] = value
            self.assertTrue(assess(state, config)["blocked"], key)

    def test_business_models(self):
        for industry, method in (("Banks - Regional", "price_tangible_book"),
                                 ("REIT - Retail", "price_affo"), ("Steel", "normalized_pe")):
            self.assertEqual(select({"industry": industry})["method"], method)
        self.assertEqual(select({}), {})
        self.assertEqual(independent_value("bank", {"book_per_share": 90, "discount_rate": .10,
                         "terminal_growth": 0, "residual_income_per_share": [1]}, {}), 100)
        self.assertEqual(independent_value("reit", {"asset_value": 1200, "liabilities": 150,
                         "other_claims": 50}, {"diluted_shares": 10}), 100)

    def test_rating_thresholds(self):
        for ret, rating in ((-11, "Sell"), (-10, "Underweight"), (0, "Hold"),
                            (10, "Overweight"), (15, "Buy"), (25, "Buy")):
            self.assertEqual(screen(ret, 3), rating)
        self.assertEqual(screen(25, 3, strong_buy=True), "Strong Buy")
        self.assertEqual(screen(15, 1.99), "Overweight")
        self.assertEqual(screen(45, None), "Buy")

    def test_forward_eps_picks_the_method_when_trailing_eps_is_withheld(self):
        facts = {"sector": "Consumer Cyclical", "industry": "Resorts & Casinos",
                 "metrics": {"forward_eps": 2.1, "revenue": 17e9, "earnings": 6.9e8}}
        self.assertEqual(select(facts)["method"], "forward_pe")

    def test_a_loss_maker_is_not_valued_on_a_forecast_profit(self):
        facts = {"sector": "Technology", "industry": "Software - Application",
                 "metrics": {"forward_eps": .4, "revenue": 1e9, "earnings": -5e7}}
        self.assertEqual(select(facts)["method"], "ev_revenue")

    def test_a_reported_nonpositive_eps_does_not_use_forward_eps(self):
        facts = {"sector": "Technology", "industry": "Software - Application",
                 "metrics": {"eps": -1.0, "forward_eps": 2.0}}
        self.assertEqual(select(facts), {})

    def test_fee_businesses_use_forward_earnings(self):
        for sector, industry in (("Financial Services", "Insurance Brokers"),
                                 ("Financial Services", "Asset Management"),
                                 ("Real Estate", "Real Estate Services")):
            facts = {"sector": sector, "industry": industry, "metrics": {"forward_eps": 5.0}}
            self.assertEqual(select(facts)["method"], "forward_pe", industry)
        self.assertEqual(select({"sector": "Financial Services", "industry": "Insurance - Life",
                                 "metrics": {"forward_eps": 5.0}}), {})

    def test_a_dividend_payer_without_trailing_eps_keeps_the_dividend_method(self):
        facts = {"sector": "Consumer Defensive", "industry": "Packaged Foods",
                 "metrics": {"dividend_per_share": 1.2, "forward_eps": 3.0, "earnings": 5e8}}
        self.assertEqual(select(facts)["profile"], "dividend")

    def test_a_fee_business_that_pays_a_dividend_uses_forward_earnings(self):
        facts = {"sector": "Financial Services", "industry": "Asset Management",
                 "metrics": {"dividend_per_share": .77, "forward_eps": 4.0}}
        self.assertEqual(select(facts)["method"], "forward_pe")

    def test_a_loss_with_revenue_missing_is_not_valued_on_a_forecast(self):
        facts = {"sector": "Technology", "industry": "Software - Application",
                 "metrics": {"forward_eps": .4, "earnings": -5e7}}
        self.assertEqual(select(facts), {})

    def test_missing_earnings_is_not_a_loss(self):
        facts = {"sector": "Industrials", "industry": "Industrial Distribution",
                 "metrics": {"forward_eps": 2.5}}
        self.assertEqual(select(facts)["method"], "forward_pe")
