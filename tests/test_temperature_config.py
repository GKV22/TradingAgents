"""Tests for the configurable sampling temperature (#178/#168).

Temperature is a cross-provider knob: when set it must reach the underlying
chat client; when unset the provider keeps its own default.
"""

import importlib

import pytest

from tradingagents.llm_clients.factory import create_llm_client


@pytest.mark.unit
class TestTemperatureForwarding:
    @pytest.mark.parametrize(
        "provider,model",
        [
            # gpt-4.1 is intentionally a non-reasoning model: the GPT-5 family
            # are reasoning models and correctly drop temperature (see
            # test_openai_reasoning_effort), so forwarding is tested on gpt-4.1.
            ("openai", "gpt-4.1"),
            ("anthropic", "claude-sonnet-5"),
            ("google", "gemini-3.5-flash"),
            ("deepseek", "deepseek-chat"),
        ],
    )
    def test_temperature_reaches_client_when_set(self, provider, model):
        llm = create_llm_client(
            provider=provider, model=model, temperature=0.0, api_key="placeholder"
        ).get_llm()
        assert llm.temperature == 0.0

    @pytest.mark.parametrize("provider,model", [
        ("openai", "gpt-4.1"),
        ("openai", "gpt-4.1-mini"),
        ("google", "gemini-2.5-flash"),
    ])
    def test_unset_temperature_is_zero_where_the_model_honours_it(self, provider, model):
        # Analysis should repeat: the same inputs should give the same call.
        llm = create_llm_client(provider=provider, model=model, api_key="placeholder").get_llm()
        assert llm.temperature == 0.0

    @pytest.mark.parametrize("provider,model", [
        ("openai", "gpt-5.2"),               # reasoning model: temperature rejected or ignored
        ("anthropic", "claude-opus-5-5"),    # Claude 4.7+ rejects sampling parameters
        ("anthropic", "claude-sonnet-4-6"),  # API version 2026-10-21 rejects them on every model
        ("google", "gemini-3.5-flash"),      # Gemini 3 is tuned for its default of 1.0
        ("deepseek", "deepseek-chat"),       # other providers keep their own default
    ])
    def test_unset_temperature_leaves_provider_default_elsewhere(self, provider, model):
        llm = create_llm_client(provider=provider, model=model, api_key="placeholder").get_llm()
        # The default is the installed library's: langchain-google-genai, for
        # one, reports 1.0 for Gemini 3 in some releases and None in others.
        provider_default = type(llm)(model=model, api_key="placeholder").temperature
        assert llm.temperature == provider_default


@pytest.mark.unit
class TestTemperatureEnvOverlay:
    def test_env_sets_temperature(self, monkeypatch):
        import tradingagents.default_config as dc
        monkeypatch.setenv("TRADINGAGENTS_TEMPERATURE", "0.2")
        importlib.reload(dc)
        # Stored on config (string from env is fine; consumed via float()).
        assert dc.DEFAULT_CONFIG["temperature"] in ("0.2", 0.2)
        assert float(dc.DEFAULT_CONFIG["temperature"]) == 0.2
        monkeypatch.delenv("TRADINGAGENTS_TEMPERATURE", raising=False)
        importlib.reload(dc)

    def test_default_temperature_is_none(self, monkeypatch):
        import tradingagents.default_config as dc
        monkeypatch.delenv("TRADINGAGENTS_TEMPERATURE", raising=False)
        importlib.reload(dc)
        assert dc.DEFAULT_CONFIG["temperature"] is None


@pytest.mark.unit
class TestProviderKwargsTemperature:
    """_get_provider_kwargs float-coerces and forwards temperature, or omits it."""

    def _kwargs_for(self, temperature):
        from tradingagents.graph.trading_graph import TradingAgentsGraph
        # Call the method without constructing the full graph.
        graph = TradingAgentsGraph.__new__(TradingAgentsGraph)
        graph.config = {"llm_provider": "openai", "temperature": temperature}
        return TradingAgentsGraph._get_provider_kwargs(graph)

    def test_float_string_coerced(self):
        assert self._kwargs_for("0.3")["temperature"] == 0.3

    def test_float_passthrough(self):
        assert self._kwargs_for(0.0)["temperature"] == 0.0

    def test_none_omitted(self):
        assert "temperature" not in self._kwargs_for(None)

    def test_empty_string_omitted(self):
        assert "temperature" not in self._kwargs_for("")
