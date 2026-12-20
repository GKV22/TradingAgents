"""Alias the shared evaluator so CLI and web use one ledger and policy store."""
import sys

from tradingagents import evaluator

sys.modules[__name__] = evaluator
