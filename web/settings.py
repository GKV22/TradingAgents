"""Settings persistence and run-config builder for the web UI."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.privacy import validate_endpoint

_SETTINGS_PATH = Path.home() / ".tradingagents" / "web_config.json"

PROVIDER_URLS: dict[str, str | None] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/",
    "xai": "https://api.x.ai/v1",
    "deepseek": "https://api.deepseek.com",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "glm": "https://api.z.ai/api/paas/v4/",
    "openrouter": "https://openrouter.ai/api/v1",
    "perplexity": "https://api.perplexity.ai",
    "ollama": "http://localhost:11434/v1",
    "google": None,
    "azure": None,
}

DEFAULT_ROLE_LLM = {
    "provider": "openai",
    "model": "gpt-4.1-mini",
    "base_url": None,
    "reasoning_effort": None,
}

DEFAULT_WEB_SETTINGS: dict[str, Any] = {
    "local_only": False,
    "llm_provider": "openai",
    "backend_url": PROVIDER_URLS["openai"],
    "quick_think_llm": "gpt-4.1-mini",
    "deep_think_llm": "gpt-4.1",
    "anthropic_effort": None,
    "google_thinking_level": None,
    "openai_reasoning_effort": None,
    "research_depth": 1,
    "analysts": ["market", "news", "fundamentals"],
    "output_language": "English",
    "data_vendors": {
        "core_stock_apis": "yfinance",
        "technical_indicators": "yfinance",
        "fundamental_data": "yfinance",
        # For article summaries and date-ranged history, use "finnhub,yfinance"
        # with FINNHUB_API_KEY set (free). Alpha Vantage news is premium-only.
        "news_data": "yfinance",
    },
    "agent_llms": {
        "analysts": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1-mini"},
        "bull_researcher": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1-mini"},
        "bear_researcher": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1-mini"},
        "research_manager": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1"},
        "trader": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1-mini"},
        "debators": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1-mini"},
        "portfolio_manager": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1"},
        "report_critic": {**DEFAULT_ROLE_LLM, "model": "gpt-4.1"},
    },
}


def load_settings(path: Path = _SETTINGS_PATH) -> dict[str, Any]:
    """Load web settings from disk, deep-merged over defaults so all keys are always present."""
    if not path.exists():
        return deepcopy(DEFAULT_WEB_SETTINGS)
    with path.open(encoding="utf-8") as f:
        saved = json.load(f)
    merged = deepcopy(DEFAULT_WEB_SETTINGS)
    if not isinstance(saved, dict):
        raise ValueError("Invalid web settings")
    for key, value in saved.items():
        if key not in merged:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


def save_settings(settings: dict[str, Any], path: Path = _SETTINGS_PATH) -> None:
    """Persist web settings to disk, creating parent directories as needed.

    Written to a temporary file and then swapped in, so a crash mid-write
    cannot leave a half-written file that every later load fails on.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, path)


def validate_settings(settings: dict[str, Any]) -> None:
    """Validate nested settings from the browser and persisted configurations."""
    cfg = {**DEFAULT_WEB_SETTINGS, **settings}
    selected = cfg["analysts"]
    if (not isinstance(selected, list) or not selected
            or any(a not in ("market", "news", "social", "fundamentals") for a in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("Select one or more distinct analysts.")
    if type(cfg["research_depth"]) is not int or cfg["research_depth"] not in (1, 2, 3):
        raise ValueError("Research depth must be 1, 2 or 3.")
    if type(cfg["local_only"]) is not bool:
        raise ValueError("Invalid local processing setting.")
    roles = cfg["agent_llms"]
    if not isinstance(roles, dict) or set(roles) != set(DEFAULT_WEB_SETTINGS["agent_llms"]):
        raise ValueError("A model is required for every agent.")
    local = cfg["local_only"] or bool(DEFAULT_CONFIG.get("local_only"))
    for role in roles.values():
        if not isinstance(role, dict) or set(role) - set(DEFAULT_ROLE_LLM):
            raise ValueError("Invalid agent configuration.")
        provider = role.get("provider")
        model = role.get("model")
        if not isinstance(provider, str) or provider not in PROVIDER_URLS:
            raise ValueError("Unknown model provider.")
        if not isinstance(model, str) or not model.strip() or len(model) > 256:
            raise ValueError("A model name is required for each role.")
        if role.get("reasoning_effort") not in (None, "low", "medium", "high"):
            raise ValueError("Unsupported reasoning effort.")
        if role.get("base_url") is not None and not isinstance(role["base_url"], str):
            raise ValueError("Invalid model endpoint.")
        validate_endpoint(provider, role.get("base_url"), local_only=local)
    if not isinstance(cfg["llm_provider"], str) or cfg["llm_provider"] not in PROVIDER_URLS:
        raise ValueError("Unknown model provider.")
    if cfg["backend_url"] is not None and not isinstance(cfg["backend_url"], str):
        raise ValueError("Invalid global endpoint.")
    validate_endpoint(cfg["llm_provider"], cfg["backend_url"])
    vendors = cfg["data_vendors"]
    if (not isinstance(vendors, dict) or set(vendors) - set(DEFAULT_WEB_SETTINGS["data_vendors"])
            or any(not isinstance(v, str) or not v.strip() for v in vendors.values())):
        raise ValueError("Invalid data vendors.")
    for key in ("output_language", "deep_think_llm", "quick_think_llm"):
        if not isinstance(cfg[key], str) or not cfg[key].strip() or len(cfg[key]) > 256:
            raise ValueError("Invalid model or language.")


def build_run_config(web_config: dict[str, Any]) -> dict[str, Any]:
    """Merge web settings over DEFAULT_CONFIG, translating UI-only keys."""
    validate_settings(web_config)
    config = deepcopy(DEFAULT_CONFIG)
    for key, value in web_config.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key] = {**config[key], **value}
        else:
            config[key] = value
    # The manager also owns reflection. Never send a local run's history to
    # a hidden global fallback left over from the default settings.
    roles = web_config.get("agent_llms", DEFAULT_WEB_SETTINGS["agent_llms"])
    pm = roles["portfolio_manager"]
    config.update(
        local_only=bool(DEFAULT_CONFIG.get("local_only") or web_config.get("local_only")),
        llm_provider=pm["provider"],
        backend_url=pm.get("base_url") or PROVIDER_URLS[pm["provider"]],
        quick_think_llm=pm["model"],
        deep_think_llm=pm["model"],
    )
    depth = web_config.get("research_depth", 1)
    config["max_debate_rounds"] = depth
    config["max_risk_discuss_rounds"] = depth
    config.pop("research_depth", None)
    return config
