# TradingAgents supervised research pilot

The six draft changes build on the trade-restriction fix. Review the combined final branch before merging in sequence. Keep live decisions under human review. This software does not submit orders.

## Reproduce the offline checks

Use a clean Python 3.12 environment. Run these commands from the repository root, with test credentials only.

```sh
python -m pip install -e '.[dev,web,ibd]' pytest-socket
(cd web/frontend && npm ci && npm run typecheck && npm run build)
python -m pytest --disable-socket --allow-unix-socket -q
python -m ruff check .
python -m pip wheel --no-deps . -w /tmp/research-wheels
```

Build the frontend before packaging. Use a loopback host. In local model mode set TRADINGAGENTS_LOCAL_ONLY=true and configure every model role for a local provider. Market data vendors still need network access. Do not publish local run logs, model credentials or outcome databases.

## Decision controls

The manager's rating and permission to act are separate. Missing sections, unsupported structured output, an incomplete critic audit or uncertain entry conditions require manual review. A veto takes precedence. A blocked Buy remains visible in the report. The graph returns Unknown as the signal when eligibility has not been verified.

The pilot uses a 12-month forecast and five ratings. Buy requires 15% expected price appreciation and at least 2x reward to risk. These cutoffs are hypotheses. Review the method, units, evidence dates, share basis, scenario probabilities and entry assumptions before relying on a run. No independent estimate means no clearance. Instruments without a supported method or sufficient dated evidence may remain blocked. Historical analysis excludes current issuer metadata and active rules. It cannot reconstruct a missing historical dataset or exclude knowledge embedded in a model.

To reproduce the synthetic control, run tests/test_phase3_valuation.py and tests/test_integration_review.py. The three scenario prices of 81, 121 and 169 at 25%, 50% and 25% give a weighted 123 against a reference 100. The independent discounted cash-flow estimate is a separate input. Pass a dated review through the Python graph config under valuation_reviews[ticker][YYYY-MM-DD]. The example in tests/test_phase3_valuation.py shows the method, horizon, currency, source and independent inputs. Do not reuse its assumptions for real issuers.

## Performance and operating limits

The Performance tab separates prospective and historical cases. It reports 7, 30, 90, 180 and 365 calendar-day horizons using matched observed sessions. The denominator retains recorded ineligible decisions and repeats. Only the first eligible case per ticker, analysis date and mode counts toward measured returns. Interrupted launches before a decision are outside this denominator. Attribution is descriptive. Missing outcomes, actual conditional fills, unpriced model usage and unsupported level comparisons must remain unknown.

SQLite is the default. To use PostgreSQL install the postgres extra and configure TRADINGAGENTS_POSTGRES_DSN before running. A connection failure stops the write. No automatic migration of legacy history occurs. For an interrupted checkpoint, retry with the same ticker, date and settings. Preserve the original evidence on a conflicting ID.

Keep parallel_analysts false until comparing serial and parallel pilots. Configure model_prices by exact model ID with input and output rates in USD per million tokens. Use scripts/summarize_execution.py to inspect recorded usage. Before production, compare fixed evidence across a benchmark, a rules-only screen, one model and the full graph. Test provider outages, independent company reconciliations, PostgreSQL recovery and real browser exports. Collect prospective observations through each horizon before claiming improvement. No cost, speed or return targets have been validated by the offline fixtures.
