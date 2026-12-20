# Investment model validation · 19 December 2026

**Decision: hold the paper portfolio.** The dated-input checks below support further testing. They do not demonstrate that model recommendations are accurate or profitable. No portfolio, brokerage order, model charge or deployment is part of this exercise.

## Financial reconciliation

The sample contains 20 US listings. The control compares a reported annual USD amount in SEC Companyfacts with the sum of four fiscal quarters reconstructed by the application at the filing date. The tolerance is one dollar. These are internal consistency checks on a single source. A quarter can itself be derived from a year-end total. A match therefore does not constitute independent verification of the filing or the investment thesis.

| Control | Matched | Unavailable | Differences |
|---|---:|---:|---:|
| Net income | 18 | 2 | 0 |
| Revenue | 14 | 6 | 0 |
| Operating cash flow | 17 | 3 | 0 |
| Capital expenditure component | 13 | 7 | 0 |
| Total | 62 | 18 | 0 |

Each available calculation was attempted three times on the same frozen input. All repeated results agreed. This does not measure model repeatability. TSM used a different reporting taxonomy. The current XOM issuer record lacked a comparable annual filing. Resolve predecessor identity and foreign share ratios before approving these issuers. Bank capex may be inapplicable. Missing components cannot be treated as zero. Full free cash flow, diluted shares, enterprise bridges, scenario probabilities and issuer-specific price targets still require independent reconciliation.

The [control file](pilot-control-results.json) contains company IDs, input hashes, periods, filing accessions and tags. The marks below show each comparison. A dash means the disclosure was missing, inapplicable or could not be reconstructed.

| Symbol | Annual period end | Income | Revenue | Operating cash flow | Capex |
|---|---|---|---|---|---|
| [MSFT](https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json) | 2026-06-30 | Match | Match | Match | Match |
| [NVDA](https://data.sec.gov/api/xbrl/companyfacts/CIK0001045810.json) | 2026-01-25 | Match | Match | Match | Match |
| [AMD](https://data.sec.gov/api/xbrl/companyfacts/CIK0000002488.json) | 2025-12-27 | Match | Match | Match | Match |
| [TSM](https://data.sec.gov/api/xbrl/companyfacts/CIK0001046179.json) | — | — | — | — | — |
| [PLTR](https://data.sec.gov/api/xbrl/companyfacts/CIK0001321655.json) | 2025-12-31 | Match | Match | Match | Match |
| [CRWD](https://data.sec.gov/api/xbrl/companyfacts/CIK0001535527.json) | 2026-01-31 | Match | — | Match | Match |
| [ZS](https://data.sec.gov/api/xbrl/companyfacts/CIK0001713683.json) | 2026-07-31 | Match | Match | Match | Match |
| [CRWV](https://data.sec.gov/api/xbrl/companyfacts/CIK0001769628.json) | 2025-12-31 | Match | Match | Match | Match |
| [GOOGL](https://data.sec.gov/api/xbrl/companyfacts/CIK0001652044.json) | 2025-12-31 | Match | — | Match | Match |
| [MNTN](https://data.sec.gov/api/xbrl/companyfacts/CIK0001891027.json) | 2025-12-31 | Match | — | — | — |
| [AMZN](https://data.sec.gov/api/xbrl/companyfacts/CIK0001018724.json) | 2025-12-31 | Match | Match | Match | Match |
| [JPM](https://data.sec.gov/api/xbrl/companyfacts/CIK0000019617.json) | 2025-12-31 | Match | — | Match | — |
| [BAC](https://data.sec.gov/api/xbrl/companyfacts/CIK0000070858.json) | 2025-12-31 | Match | Match | Match | — |
| [WFC](https://data.sec.gov/api/xbrl/companyfacts/CIK0000072971.json) | 2025-12-31 | Match | Match | Match | — |
| [O](https://data.sec.gov/api/xbrl/companyfacts/CIK0000726728.json) | 2025-12-31 | Match | Match | Match | Match |
| [PLD](https://data.sec.gov/api/xbrl/companyfacts/CIK0001045609.json) | 2025-12-31 | Match | Match | Match | — |
| [XOM](https://data.sec.gov/api/xbrl/companyfacts/CIK0002115436.json) | — | — | — | — | — |
| [CVX](https://data.sec.gov/api/xbrl/companyfacts/CIK0000093410.json) | 2025-12-31 | Match | Match | Match | Match |
| [WMT](https://data.sec.gov/api/xbrl/companyfacts/CIK0000104169.json) | 2026-01-31 | Match | Match | Match | Match |
| [COST](https://data.sec.gov/api/xbrl/companyfacts/CIK0000909832.json) | 2026-08-30 | Match | Match | Match | Match |

## Dated market checks

Each symbol had 50 observed sessions through 18 December. A diagnostic screen compared the 16 November 2026 adjusted close with its trailing 20-session mean. Above implied positive excess return, otherwise negative. All 20 had matching stock, SPY and sector ETF endpoints on 17 November and on 23 November and 16 December. The screen matched the direction of excess return in 13 of 20 cases at seven days and 12 at 30 days. These overlapping observations use a selected universe, a single date and retrospective adjusted closes. They are unsuitable for performance claims. No trades or fills were assumed. The longer horizons are unobserved.

To reproduce, place frozen EDGAR JSON under co/SYMBOL.json and lowercase Stock Analysis [stock](https://stockanalysis.com/stocks/msft/history/) and [ETF](https://stockanalysis.com/etf/spy/history/) history HTML under prices/symbol with no extension. Run python -m scripts.validate_pilot SNAPSHOT_ROOT. Compare hashes before interpreting discrepancies. The public pages roll forward and a fresh download will differ. Only the control metadata is committed.

## Controls added and release conditions

- The independent validator reruns the forecast hurdle at the proposed entry. A hypothetical entry of 150 against a weighted 123 now fails even when the reference quote of 100 passes. Dated reviewer records require reviewer, period_end and scenario_sources keyed by bear, base and bull. Supply base_metric and base_basis for methods without a direct per-share anchor. Source strings are compared against reviewer records. A human must verify the records themselves.
- A simulated position requires an explicit next_matched_close convention, known costs, no conditional trigger and no specified entry price. Missing sessions remain unresolved. A position with a specified price requires separate fill evidence and earns no modelled return here.
- A local two-analyst stub benchmark measured 8.32 ms median serial versus 12.00 ms parallel over 20 measured invocations following one warm-up per mode. Both used one shared quote per run. Retain serial execution by default. Run python -m scripts.benchmark_graph to repeat. This excludes network and model latency, and gives no evidence of live cost savings.
- Run the isolated PostgreSQL CI job. This workspace denied creation of the local database socket, so successful SQLite tests cannot sign off PostgreSQL.
- Freeze issuer-level evidence, then run the same single-model and multi-agent configurations three times per issuer. Record missing cases and refusals, human review, cost, latency and the exact model version. Require zero material calculation errors and unsupported Buys, full veto enforcement, at least 98% completion and 90% rating agreement. Compare the proposed 30% latency and 25% cost improvements on identical workloads.
- Withhold the 90-day paper pilot until these gates are reviewed. Longer comparisons require additional observations even after the pilot.
