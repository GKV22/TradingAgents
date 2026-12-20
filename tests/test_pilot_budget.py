import json
import sqlite3

import pytest

httpx = pytest.importorskip("httpx2")

from scripts.claude_comparison import (  # noqa: E402
    CAP,
    MODEL,
    Budget,
    PilotModel,
    StopBatch,
    evaluate,
)


def test_live_client_transport_and_cap(tmp_path):
    def respond(request):
        return httpx.Response(
            200,
            json={
                "id": "msg_mock",
                "type": "message",
                "model": MODEL,
                "role": "assistant",
                "content": [{"type": "text", "text": "Test"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 50, "output_tokens": 10},
            },
        )

    dbfile = tmp_path / "budget.db"
    transport = Budget(dbfile, httpx.MockTransport(respond))
    with httpx.Client(transport=transport) as client:
        model = PilotModel(
            model=MODEL,
            api_key="test",
            base_url="https://api.anthropic.com",
            http_client=client,
            max_retries=0,
            max_tokens=2048,
        )
        assert model.invoke("Hello").content == "Test"
        with sqlite3.connect(dbfile) as db:
            assert db.execute("SELECT micros FROM costs").fetchone()[0] == 200
            db.execute("UPDATE costs SET micros=?", (CAP - 1,))
        with pytest.raises(StopBatch):
            model.invoke("Hello")


def test_timeout_persists_reservation(tmp_path):
    def timeout(request):
        raise httpx.ReadTimeout("test")

    transport = Budget(tmp_path / "db", httpx.MockTransport(timeout))
    with httpx.Client(transport=transport) as client:
        for text in ("unresolved", "Unsettled"):
            with pytest.raises(StopBatch, match=text):
                client.post(
                    "https://api.anthropic.com/v1/messages",
                    json={"model": MODEL, "max_tokens": 2048},
                )


def test_two_modes_use_offline_packet(tmp_path):
    def respond(request):
        data = json.loads(request.content)
        tool = (data.get("tools") or [{}])[0].get("name")
        block = {"type": "text", "text": "Synthetic offline test evidence. " * 20}
        if "overall_verdict" in json.dumps(data.get("output_config", {})):
            block = {"type": "text", "text": json.dumps({
                "overall_verdict": "needs_revision", "assessment": "Missing filings",
                "confidence_in_report": 2, "confidence_in_recommendation": 1,
                "errors": [], "required_before_upgrade": ["Verify latest filing"],
            })}
        elif "investment_thesis" in json.dumps(data.get("output_config", {})):
            block = {
                "type": "text",
                "text": json.dumps(
                    {
                        "rating": "Hold",
                        "executive_summary": "Test",
                        "investment_thesis": "Test",
                        "do_not_trade_reason": "mock",
                        "do_not_trade": True,
                    }
                ),
            }
        elif tool == "PortfolioDecision":
            block = {
                "type": "tool_use",
                "id": "toolu_test",
                "name": tool,
                "input": {
                    "rating": "Hold",
                    "executive_summary": "Test",
                    "investment_thesis": "Test",
                    "do_not_trade_reason": "mock",
                    "do_not_trade": True,
                },
            }
        return httpx.Response(
            200,
            json={
                "id": "msg_mock",
                "type": "message",
                "model": MODEL,
                "role": "assistant",
                "content": [block],
                "stop_reason": "tool_use" if block["type"] == "tool_use" else "end_turn",
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )

    with httpx.Client(transport=Budget(tmp_path / "db", httpx.MockTransport(respond))) as client:
        model = PilotModel(
            model=MODEL,
            api_key="test",
            base_url="https://api.anthropic.com",
            http_client=client,
            max_retries=0,
            max_tokens=2048,
        )
        for mode in ("single", "graph"):
            record = evaluate(model, {"ticker": "TEST", "day": "2026-11-16"}, mode)
            json.dumps(record, allow_nan=False)
            assert record["eligibility"] == "blocked"
            assert record["rating"] == "Hold"
            if mode == "graph":
                assert record["verdict"] == "needs_revision"
                assert "Critic prerequisite: Verify latest filing" in record["reasons"]
