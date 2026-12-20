from unittest.mock import MagicMock

import pytest

from tradingagents.agents.critics.report_critic import Audit, create_report_critic
from tradingagents.integrity import parse_audit


def record():
    return {
        "overall_verdict": "clean",
        "confidence_in_report": 4,
        "confidence_in_recommendation": 2,
        "assessment": "Verify earnings",
        "required_before_upgrade": ["Check filing"],
        "errors": [
            {
                "category": "valuation_error",
                "severity": "critical",
                "agent": "manager",
                "claim": "Target 100",
                "issue": "Wrong units",
                "correction": "Reconcile inputs",
                "reusable_rule": True,
                "policy_scope": ["banks"],
            }
        ],
    }


def test_critical_override_and_round_trip():
    model = MagicMock()
    model.with_structured_output.return_value.invoke.return_value = Audit(**record())
    result = create_report_critic(model)(
        {"company_of_interest": "ABC", "final_trade_decision": "Rating: Buy"}
    )
    review = parse_audit(result["analyst_review"])
    assert review["run_summary"]["overall_verdict"] == "do_not_trade"
    assert review["errors"] == record()["errors"]
    assert review["decision"]["original_action"] == "Buy"
    assert model.with_structured_output.return_value.invoke.call_count == 1


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"overall_verdict": "clean"},
        dict(record(), confidence_in_report=8),
        dict(record(), assessment=""),
        dict(record(), errors=record()["errors"] * 4),
    ],
)
def test_bad_critic_output_is_unavailable(value):
    model = MagicMock()
    model.with_structured_output.return_value.invoke.return_value = value
    state = {"company_of_interest": "ABC", "final_trade_decision": "Rating: Buy"}
    result = create_report_critic(model)(state)
    assert result["critic_error"] and not result["analyst_review"]
    assert state["final_trade_decision"] == "Rating: Buy"


def test_foreign_disclosures_are_separate_and_dated():
    from datetime import date

    from tradingagents.dataflows.financial_measures import annual_ifrs

    prior = {
        "form": "20-F",
        "filed": "2025-02-25",
        "accn": "a",
        "start": "2024-01-01",
        "end": "2024-12-31",
        "val": 500,
    }
    future = {**prior, "filed": "2026-02-26", "val": 600}
    raw = {"facts": {"ifrs-full": {"Revenue": {"units": {"TWD": [prior, future]}}}}}
    (row,) = annual_ifrs(raw, date(2025, 12, 31))
    assert row["amount"] == 500 and row["currency"] == "TWD"
    assert annual_ifrs(raw, date(2026, 12, 31))[0]["stale"]


def test_competing_revenues_suppress_margins():
    from datetime import date

    from tradingagents.dataflows.financial_measures import evidence_panel

    def rows(amount):
        return {
            "units": {
                "USD": [
                    {
                        "start": f"2025-{start}",
                        "end": f"2025-{end}",
                        "val": amount,
                        "filed": "2026-02-01",
                    }
                    for start, end in [
                        ("01-01", "03-31"),
                        ("04-01", "06-30"),
                        ("07-01", "09-30"),
                        ("10-01", "12-31"),
                    ]
                ]
            }
        }

    raw = {
        "facts": {
            "us-gaap": {
                "Revenues": rows(110),
                "SalesRevenueNet": rows(100),
                "OperatingIncomeLoss": rows(10),
                "NetIncomeLoss": rows(8),
            }
        }
    }
    panel = evidence_panel(raw, date(2026, 2, 2), date(2025, 12, 31))
    assert len(panel["revenue_conflicts"]) == 2
    from tradingagents.dataflows.fact_sheet import _sec_section, _Sheet

    sheet = _Sheet()
    snap = {"financial_inputs":raw, "quarters":[{"end":date(2025,12,31),"revenue":110}]}
    _sec_section(sheet, snap, 900, date(2026,2,2))
    assert sheet.revenue_conflict
    assert "Quarter ended" not in str(sheet.lines)
    assert "TTM revenue:" not in str(sheet.lines)
    assert panel["values"]["earnings"] == 32
    assert "revenue" not in panel["values"] and "operating_margin" not in panel["values"]


def test_hold_is_not_automatically_neutral():
    from tests.test_integration_review import complete
    from tradingagents.integrity import review

    state, _ = complete()
    state["decision_data"]["rating"] = "Hold"
    state["final_trade_decision"] = "Rating: Hold"
    assert review(state, {"blocked": False})["view_basis"] == "unverified_hold"
    assert review(state, {"blocked": False, "expected_pct": 5})["view_basis"] == "supported_neutral"


def test_critic_sees_structured_assumptions_without_extra_keys():
    from tests.test_phase3_valuation import sample

    state, _ = sample()
    state["decision_data"].update(
        entry_price=100, stop_loss=90, position_size_pct=2, internal_secret="do not include"
    )
    model = MagicMock()
    model.with_structured_output.return_value.invoke.return_value = Audit(**record())
    create_report_critic(model)(state)
    prompt = model.with_structured_output.return_value.invoke.call_args.args[0]
    assert '"weight_pct": 25.0' in prompt and '"entry_price": 100' in prompt
    assert '"stop_loss": 90' in prompt and '"position_size_pct": 2' in prompt
    assert "internal_secret" not in prompt and "do not include" not in prompt


def test_clean_verdict_with_unresolved_checks_cannot_clear():
    from tests.test_integration_review import complete
    from tradingagents.integrity import review

    state, _ = complete()
    data = record()
    data["errors"] = []
    from tradingagents.agents.critics.report_critic import render_audit

    state["analyst_review"] = render_audit(Audit(**data), "Buy")
    result = review(state, {"blocked": False})
    assert result["eligibility"] == "review"
    assert "Critic prerequisite: Check filing" in result["reasons"]


def test_reservation_includes_analyst_and_debate_evidence(tmp_path):
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    graph = object.__new__(TradingAgentsGraph)
    graph.config = {"results_dir": str(tmp_path)}
    state = {"run_id":"repeat", "market_report":"original", "investment_plan":"first"}
    graph._reserve_run(state)
    graph._reserve_run(state)
    for field in ("market_report", "investment_plan", "risk_debate_state"):
        with pytest.raises(ValueError, match="different evidence"):
            graph._reserve_run({**state,field:"changed"})
