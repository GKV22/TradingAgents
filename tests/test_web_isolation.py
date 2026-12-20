"""Web paths, isolated stream state and durable settings updates."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from web import report_writer, server, settings


@pytest.mark.parametrize("ticker,day", [
    ("../AAA", "2025-01-01"), ("NUL.txt", "2025-01-01"), ("AAA.", "2025-01-01"),
    ("AAA", "../../file"), ("AAA", "20250101"),
])
def test_report_inputs_checked_before_writing(ticker, day, tmp_path, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_REPORTS_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        report_writer.save_report(ticker, day, [], None, 0)
    assert not list(tmp_path.iterdir())
    client = TestClient(server.app, base_url="http://localhost")
    assert client.post("/api/analyze", json={"ticker": ticker, "date": day}).status_code == 422


@pytest.mark.parametrize("path", ["/assets/%2E%2E/file", "/C%3A/file", "/NUL.txt", "/a%5Cb"])
def test_invalid_paths_rejected_before_static_lookup(path):
    client = TestClient(server.app, base_url="http://localhost")
    assert client.get(path).status_code == 404


def test_interleaved_streams_keep_independent_sections():
    first, second = (set(), {}), (set(), {})
    stats = SimpleNamespace(get_stats=dict)

    def sections(state, text):
        events = server._translate_chunk({"market_report": text}, ["market"], stats, 0, *state)
        return [e["content"] for e in events if e["type"] == "report_section"]

    assert sections(first, "one") == ["one"]
    assert sections(second, "two") == ["two"]
    assert sections(first, "one") == []
    assert first[1] == {"market": "one"}
    assert second[1] == {"market": "two"}


@pytest.mark.parametrize("bad", [
    {"research_depth": True}, {"local_only": "false"}, {"google_thinking_level": []},
    {"anthropic_effort": "invalid"}, {"agent_llms": {"trader": {"model": []}}},
])
def test_invalid_settings_do_not_replace_previous_file(tmp_path, monkeypatch, bad):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(server, "SETTINGS_PATH", path)
    settings.save_settings({"research_depth": 2}, path)
    client = TestClient(server.app, base_url="http://localhost")
    assert client.post("/api/settings", json=bad).status_code == 422
    assert settings.load_settings(path)["research_depth"] == 2
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError):
        settings.load_settings(path)


def test_run_settings_are_independent(tmp_path):
    source = settings.load_settings(tmp_path / "missing")
    run = settings.build_run_config(source)
    run["agent_llms"]["trader"]["model"] = "other"
    run["analysts"].clear()
    assert source == settings.DEFAULT_WEB_SETTINGS
    assert source["analysts"]


def test_failed_replace_preserves_settings_and_removes_temp(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    settings.save_settings({"research_depth": 2}, path)

    def fail(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(settings.os, "replace", fail)
    with pytest.raises(OSError):
        settings.save_settings({"research_depth": 3}, path)
    assert list(tmp_path.iterdir()) == [path]
    assert settings.load_settings(path)["research_depth"] == 2


def test_concurrent_settings_writers_use_distinct_files(tmp_path):
    path = tmp_path / "settings.json"
    values = [{"output_language": str(i), "research_depth": i % 3 + 1} for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda value: settings.save_settings(value, path), values))
    assert json.loads(path.read_text(encoding="utf-8")) in values
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("depth,env,debate", [(1, None, 2), (3, None, 3), (1, "1", 1)])
def test_web_debate_has_at_least_two_exchanges(monkeypatch, depth, env, debate):
    monkeypatch.delenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", raising=False)
    if env:
        monkeypatch.setenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", env)
    run = settings.build_run_config({**settings.DEFAULT_WEB_SETTINGS, "research_depth": depth})
    assert run["max_debate_rounds"] == debate
    assert run["max_risk_discuss_rounds"] == depth
