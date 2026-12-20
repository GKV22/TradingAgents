# Critic retest and evidence coverage

The original 60 multi-agent assessments all ran out of space before the critic finished. The revised critic requests at most three prioritized findings and three prerequisites, and renders its validated result locally. Retain critical findings ahead of minor issues. A malformed response requires review. A critical finding overrides a clean verdict. Required checks prevent clearance even if the summary reports no concerns.

## Narrow retest

Five companies were selected because the original runs either disagreed across methods or changed rating between identical passes. Each received one further multi-agent run using the same frozen company packet, low effort and 2,048 output tokens per call. The reruns tested the compact critic in the Windows runner. They did not use the new supplement, later safeguards or a new single-model comparison.

| Symbol | Manager view | Critic | Critic tokens | Eligibility |
|---|---|---|---:|---|
| TSM | Underweight | Needs revision | 728 | Blocked |
| CRWV | Hold | Needs revision | 754 | Blocked |
| XOM | Underweight | Needs revision | 746 | Blocked |
| ZS | Underweight | Do not trade | 827 | Blocked |
| MNTN | Hold | Needs revision | 732 | Blocked |

All five results were readable. This sample cannot establish a 98% completion rate across the full universe. It also cannot establish a change in rating consistency.

## Hold and data coverage

All 52 original multi-agent Holds and 57 single-model Holds carried explicit trading restrictions. The controlled prompt required withholding clearance and lacked an independent valuation. These results cannot distinguish conservative investment views from responses to limited evidence. The eligibility record now distinguishes an unverified Hold from a neutral view supported by a reconciled expected return. No quota for directional ratings is imposed.

Run python -m scripts.pilot_supplement CACHE_DIRECTORY with the local SEC cache directory. The command reads cached facts only. It checks the CIK and dates and reports the source digest alongside the original snapshot comparison. A different digest requires independent reconciliation before combining inputs. The first local run produced 99 trailing or balance-sheet measures across 10 issuers. No locally cached source was byte-identical to the corresponding frozen file. Foreign annual amounts stay separate from trailing US GAAP measures. Conflicting revenue definitions suppress dependent calculations, including the rendered ratios.

## Before release

Keep paper trading disabled. Resolve missing and stale data, independently review the sector inputs and compare both paths on the same enriched information. Repeat the three-pass consistency check and require complete critic reviews. Do not combine these five retries with the original performance sample.
