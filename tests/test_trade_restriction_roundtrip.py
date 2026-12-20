import unittest

from tradingagents.agents.schemas import PortfolioDecision, render_pm_decision
from tradingagents.agents.utils.rating import is_do_not_trade, parse_rating


class TradeRestrictionTests(unittest.TestCase):
    def render(self, blocked, reason):
        return render_pm_decision(PortfolioDecision(
            rating="Buy",
            do_not_trade=blocked,
            do_not_trade_reason=reason,
            executive_summary="Verify data.",
            investment_thesis="Check filings.",
        ))

    def test_structured_flag_survives_rendering(self):
        for reason in ("No", "false", "None", "Not verified", "No reliable EPS", None, " "):
            with self.subTest(reason=reason):
                report = self.render(True, reason)
                self.assertTrue(is_do_not_trade(report))
                self.assertEqual(parse_rating(report), "Buy")
                self.assertFalse(is_do_not_trade(self.render(False, reason)))

    def test_legacy_reasons(self):
        for reason in ("No audited figures", "Not reconciled", "None of the prices match",
                       "False assumptions", "N/A in filing", ""):
            with self.subTest(reason=reason):
                self.assertTrue(is_do_not_trade(f"**DO NOT TRADE**: {reason}"))

    def test_negative_answers_and_prose(self):
        for answer in ("No", "False", "none", "N/A", "no."):
            self.assertFalse(is_do_not_trade(f"**DO NOT TRADE**: {answer}\r\n"))
        self.assertFalse(is_do_not_trade("**Executive Summary**: text\n**DO NOT TRADE**: Yes"))

    def test_conflicting_headers_preserve_restriction(self):
        self.assertTrue(is_do_not_trade("DO NOT TRADE: No\n**DO NOT TRADE:** Not verified"))
