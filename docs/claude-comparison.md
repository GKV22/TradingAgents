# Frozen comparison · 20 companies

The decision date is November 16, 2026. The private evidence file is separate from this public branch. The runner verifies its digest, limits the provider to Claude Sonnet 5.5 and pairs one structured model assessment with one multi-agent graph for each company, in three passes. Individual graph runs involve many billable requests. The batch can stop early.

## Running the comparison

Install the claude-pilot extra in an isolated Python 3.12 environment and configure ANTHROPIC_API_KEY in the process environment. Do not include credentials in source files, chat or command arguments. Use one dedicated environment and retain its local ledger across restarts.

```sh
python -m pip install -e '.[claude-pilot]'
python -m scripts.claude_comparison TradingAgents-20-Evidence.json
python -m scripts.claude_comparison TradingAgents-20-Evidence.json --execute
```

The first invocation validates the packets without calling the service. The second makes paid requests. Results and the budget database live in ~/.tradingagents/sonnet-pilot-20261116. Never run a second copy with a separate ledger against the same authorization. Each attempt reserves an estimated upper bound using request bytes plus framing and the full 2,048 output allowance. The standard API rates used are $2 and $10 per million input and output tokens respectively. Recheck provider pricing before execution. An ambiguous response, timeout or insufficient remaining funds stops processing. No automatic SDK retries are enabled. Keep the ledger intact and reconcile any unresolved charges with the provider.

## Interpretation

The three passes replay the same inputs. Outcome labels, future returns and the diagnostic screening signal are excluded. Archived news and sentiment were unavailable, so external tools cannot add new evidence. There are no independent valuation approvals in these packets. The comparison tests research consistency only, and trading clearance must stay withheld. Model training can include later information even when prompts are dated. This is not a prospective performance record.

Count completed, failed and missing cases separately. Require three readable ratings on matching evidence for a consistency comparison. Score against the same dated stock and benchmark endpoints as the simple screen. Keep incomplete and blocked calls visible and exclude them from investment performance. Never treat a parser fallback as a verified recommendation.
