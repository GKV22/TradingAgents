"""Web controls and report persistence without any external provider calls."""

import asyncio
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from web import report_writer, server
from web.settings import DEFAULT_WEB_SETTINGS, build_run_config


def test_invalid_configuration_never_reserves_worker(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(server, "SETTINGS_PATH", path)
    client = TestClient(server.app, base_url="http://localhost")
    for value in (None, [], ["market", "market"], ["foo"], [["news"]]):
        path.write_text(json.dumps({"analysts": value}))
        response = client.post("/api/analyze", json={"ticker": "AAA", "date": "2025-01-01"})
        assert response.status_code == 422
        assert not server._analysis_running


def test_model_boundary_and_local_reflection():
    cfg = deepcopy(DEFAULT_WEB_SETTINGS)
    cfg["agent_llms"]["trader"]["base_url"] = "https://example.invalid/v1"
    with pytest.raises(ValueError):
        build_run_config(cfg)
    cfg["local_only"] = True
    for role in cfg["agent_llms"].values():
        role.update(provider="ollama", model="test", base_url=None)
    run = build_run_config(cfg)
    assert run["llm_provider"] == "ollama"
    assert run["quick_think_llm"] == "test"
    cfg["agent_llms"]["trader"]["provider"] = "openai"
    with pytest.raises(ValueError):
        build_run_config(cfg)


def test_host_and_origin_must_be_unambiguous():
    client = TestClient(server.app, base_url="http://localhost")
    for host in ("other@localhost", "localhost:invalid", "localhost:65536", "localhost/path"):
        assert client.get("/api/settings", headers={"host": host}).status_code == 421
    assert client.post("/api/stop", headers={"origin": "https://localhost"}).status_code == 403


def test_startup_error_is_terminal_and_releases_worker(monkeypatch, tmp_path):
    import tradingagents.graph.trading_graph as tg

    def fail(*args, **kwargs):
        raise RuntimeError("private")

    monkeypatch.setattr(tg, "TradingAgentsGraph", fail)
    monkeypatch.setattr(server, "SETTINGS_PATH", tmp_path / "settings.json")

    async def scenario():
        for _ in range(2):
            response = await server.analyze({"ticker": "AAA", "date": "2025-01-01"})
            events = [json.loads(line[6:]) async for line in response.body_iterator]
            assert events[-1]["type"] == "error"
            assert events[-1]["run_id"] == response.headers["X-Run-ID"]
            assert "private" not in str(events)
            assert not server._analysis_running

    asyncio.run(scenario())


def test_report_blocks_external_images_and_flags_incomplete(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr(report_writer, "_html_to_pdf", lambda *_: False)
    path = report_writer.save_report("AAA", "2025-01-01",
                                     [("Market", "**[INCOMPLETE REPORT: truncated]**\n"
                                                 "![image](https://example.invalid/a.png)")],
                                     "Buy", 2, expected=["Market"])
    html = path.read_text(encoding="utf-8")
    assert "<img" not in html
    assert "missing sections: Market" in html
    assert "Complete — decision" not in html
