from contextvars import ContextVar
from copy import deepcopy

import tradingagents.default_config as default_config

# Use default config but allow it to be overridden
_current: ContextVar[dict | None] = ContextVar("dataflow_config", default=None)


def initialize_config():
    """Initialize the configuration with default values."""
    if _current.get() is None:
        reset_config({})


def set_config(config: dict):
    """Update the configuration with custom values.

    Dict-valued keys (e.g. ``data_vendors``) are merged one level deep so a
    partial update like ``{"data_vendors": {"core_stock_apis": "alpha_vantage"}}``
    keeps the other nested keys from the default; scalar keys are replaced.
    """
    _config = get_config()
    incoming = deepcopy(config)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(_config.get(key), dict):
            _config[key].update(value)
        else:
            _config[key] = value
    _current.set(_config)


def reset_config(config: dict):
    """Begin a run without inheriting previous provider or tool overrides."""
    _current.set(None)
    set_config(config)


def get_config() -> dict:
    """Get the current configuration."""
    return deepcopy(_current.get() or default_config.DEFAULT_CONFIG)


# Initialize with default config
initialize_config()
