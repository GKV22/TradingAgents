"""Compatibility alias for the shared evaluation service."""
import sys
from tradingagents import evaluator

sys.modules[__name__] = evaluator
