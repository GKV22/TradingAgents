"""Settings persistence and run-config builder for the web UI."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.privacy import validate_endpoint

# On Windows, overlapping replacements or a reader holding the target
# open can prevent an atomic rename. Keep disk access serialized in-process.
_settings_lock = threading.Lock()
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
    with _settings_lock, path.open(encoding="utf-8") as f:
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
    validate_settings(merged)
    return merged


def save_settings(settings: dict[str, Any], path: Path = _SETTINGS_PATH) -> None:
    """Persist web settings to disk, creating parent directories as needed.

    Written to a temporary file and then swapped in, so a crash mid-write
    cannot leave a half-written file that every later load fails on.
    """
    snapshot = deepcopy(settings)
    validate_settings(snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", delete=False
        ) as tmp:
            temporary = Path(tmp.name)
            json.dump(snapshot, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        with _settings_lock:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_Name = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"\S")]
_Effort = Literal["low", "medium", "high"]


class _Role(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    provider: _Name
    model: _Name
    base_url: str | None = None
    reasoning_effort: _Effort | None = None


class _Settings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    local_only: bool
    llm_provider: _Name
    backend_url: str | None
    quick_think_llm: _Name
    deep_think_llm: _Name
    anthropic_effort: Literal["low", "medium", "high", "max", "xhigh"] | None
    google_thinking_level: Literal["minimal", "low", "medium", "high"] | None
    openai_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None
    research_depth: int = Field(ge=1, le=3)
    analysts: list[Literal["market", "news", "social", "fundamentals"]] = Field(min_length=1, max_length=4)
    output_language: _Name
    data_vendors: dict[str, _Name]
    agent_llms: dict[str, _Role]


def validate_settings(settings: dict[str, Any]) -> None:
    """Check structure before applying provider and local-only restrictions."""
    cfg = _Settings.model_validate({**DEFAULT_WEB_SETTINGS, **settings})
    if len(set(cfg.analysts)) != len(cfg.analysts):
        raise ValueError("Select distinct analysts.")
    if set(cfg.agent_llms) != set(DEFAULT_WEB_SETTINGS["agent_llms"]):
        raise ValueError("A model is required for every agent.")
    if set(cfg.data_vendors) - set(DEFAULT_WEB_SETTINGS["data_vendors"]):
        raise ValueError("Invalid data vendors.")
    local = cfg.local_only or bool(DEFAULT_CONFIG.get("local_only"))
    for role in cfg.agent_llms.values():
        if role.provider not in PROVIDER_URLS:
            raise ValueError("Unknown model provider.")
        validate_endpoint(role.provider, role.base_url, local_only=local)
    if cfg.llm_provider not in PROVIDER_URLS:
        raise ValueError("Unknown model provider.")
    validate_endpoint(cfg.llm_provider, cfg.backend_url)


def build_run_config(web_config: dict[str, Any]) -> dict[str, Any]:
    """Merge web settings over DEFAULT_CONFIG, translating UI-only keys."""
    web_config = deepcopy(web_config)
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
    # Both sides reply by default; only an explicit env value removes the floor.
    config["max_debate_rounds"] = depth if os.environ.get("TRADINGAGENTS_MAX_DEBATE_ROUNDS") else max(2, depth)
    config["max_risk_discuss_rounds"] = depth
    config.pop("research_depth", None)
    return config
