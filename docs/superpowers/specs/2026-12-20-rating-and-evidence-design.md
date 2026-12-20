# One rating method, four separate assessments

Date: 2026-12-20. Status: **revision 2, approved by the owner on 2026-12-20. Nothing built yet.**
Base: [PR #14](https://github.com/GKV22/TradingAgents/pull/14) at `3042082`, plus two commits that exist only on the owner's computer (section 3).

## 1. Why

The owner's complaint: the tool always leans the same way and does not debate or analyse like a serious investment tool.

We ran it on randomly drawn US stocks. Nine of 20 runs finished before the OpenAI credit ran out: eight Overweight, one Hold. Older saved runs were 21 Hold and one Overweight. PR #14's own notes report 52 Holds in 60 multi-agent ratings on another model, though its test prompt told that model to withhold clearance. The lean changes direction, but the tool barely separates one stock from another.

Causes found in the nine reports and the code:

| # | Finding | Evidence |
|---|---|---|
| A | Nothing makes the rating agree with the tool's own valuation | MGM: own value $27.04, price $33.56, rated Overweight |
| B | The printed price target can contradict the valuation | MGM prints $36.00, the analysts' median, which the same report says it did not use |
| C | Base cases often restate today's price | OLLI, GBCI, WTW and MTSI multiply an EPS by about today's P/E on that same EPS |
| D | The rating is written before the valuation | `rating` is the first field the Portfolio Manager fills in. Likely contributor, not proven |
| E | The Research Manager cannot see the analysts' reports | In 7 of 9 runs it discounted figures as unverified. For ORA, four of five were in the tool's own report |
| F | Forecast changes, sector performance and peers are never fetched | MGM's next-year EPS forecast fell 31% in 90 days. The report calls a cut a future risk |
| G | The bull never answers the bear | One turn each |

PR #14 addresses part of A and B. It does not address C to G.

## 2. What the review changed

Revision 1 was written without knowing about PR #14. Each review point was checked against PR #14's code and on the 20 test stocks.

| Point | Result | What this revision does |
|---|---|---|
| A. Keep PR #14's valuation controls | Agreed, with one problem: today they cannot run on real data (section 4) | Builds on them, repairs the inputs, and loosens no trading restriction |
| B. Separate attractiveness from eligibility | Agreed. PR #14 stores them separately, but its rating still depends on human approval | Four assessments (section 6) |
| C. Never force a spread of ratings | Agreed | The limit becomes a reason to investigate, not a pass mark (section 11) |
| D. Bring peer comparison forward | Agreed, as a check on the multiple and not as the answer | Section 7 |
| E. One rating method | Agreed. PR #14 itself states its cut-offs in three places | One function, using PR #14's cut-offs (section 5) |
| Branch mismatch | Correct. `c66fd9a` and `810f8ef` were never pushed | Section 3 |

## 3. Reconciling the branches first

PR #14 combines PRs #3 to #13 with `main`. It does not contain two local commits:

- `c66fd9a`: share classes such as BRK.B
- `810f8ef`: marks StockTwits posts as untrusted text, so a post cannot give the agents instructions

A trial merge gives one conflict, in `report_critic.py`.

1. Start a new branch from PR #14's latest commit. PR #14's own branch is not touched.
2. Add the two commits and resolve the conflict.
3. Pass the full test suite before any new work starts.

PR #14 on this Windows machine: 1,159 passed, 4 skipped, and one test in `test_phase5_execution.py` that fails in some runs and passes in others. That needs a fix or an explanation in this step. GitHub shows no automated check results for PR #14's latest commit.

PR #2 stays out. PR #14 already carries its own version of that valuation work.

## 4. Make PR #14's valuation run on real stocks

We gave PR #14's gate the real data for all 20 stocks, plus a well-formed set of scenarios. **It produced a valuation upside for none of them.** Causes:

| Cause | Stocks | Repair |
|---|---:|---|
| It looks for a Yahoo field, `consensusCurrency`, that Yahoo does not return. Every analyst estimate is dropped. The test data includes the field, so the tests pass | 20 | Read the `currency` column that Yahoo's estimate tables do have. Use Yahoo's real shape in the test data |
| A data dispute removes trailing EPS, and then no valuation method is chosen | 6 | Choose the method from forward EPS when trailing EPS is withheld |
| No method for insurance brokers, asset managers and real estate services | 3 | Treat these fee businesses as earnings businesses (forward P/E) |
| Banks need a capital ratio and a return figure that nothing fetches | 3 | Compute the upside from tangible book value. The missing figures still block trading |
| EV/EBITDA needs an `excess_cash` figure that nothing sets | 1 | Use the fact sheet's cash and short-term investments |
| REITs need a cash-flow figure (AFFO) that has no free source | 1 | Not repaired. Shown as "not available" |

Some stocks have more than one cause. In a dry run these repairs gave a usable calculation for 19 of 20 stocks.

The principle behind the repairs: **missing proof blocks trading, not arithmetic.** If the numbers for the calculation exist, the upside is shown. Every gap stays on the list of reasons trading is blocked.

## 5. One rating method

### 5.1 The rule

One function, PR #14's `screen()`, decides the rating everywhere. PR #14 repeats the cut-offs in the Portfolio Manager's prompt, and the Hold band in `integrity.py`. Both copies go.

The starting rating comes from the probability-weighted value in 12 months, against today's price:

| Expected return | Starting rating |
|---|---|
| +15% or more | Buy if the bull-case gain is at least twice the bear-case loss, otherwise Overweight |
| +10% to under +15% | Overweight |
| 0% to under +10% | Hold |
| −10% to under 0% | Underweight |
| Below −10% | Sell |

Then measured evidence (section 7) can move it **one step**, up if net positive or down if net negative. Buy always needs the 2-to-1 test. If price is already at or below the bear case, there is no loss to compare and the test counts as passed.

The cut-offs are PR #14's. Revision 1's own table is dropped. The differences from PR #14:

- Human approval no longer decides the rating. Today a stock at +10% to +15% gets no rating without it. Approval moves to trading eligibility.
- A return of +15% or more that fails the 2-to-1 test becomes Overweight. Today it gets no rating.
- The evidence step is new.

PR #14's scale suits a 12-month view better than revision 1's: a stock expected to lose money over a year is not neutral. Neither set of numbers has been calibrated against results.

### 5.2 How the rating is produced

1. The Portfolio Manager fills in PR #14's scenario inputs, which move ahead of the rating. `ResearchPlan` also puts its reasoning before its recommendation.
2. Code computes the value, upside and rating. The price target is always the weighted value.
3. If the manager's own rating differs, it is asked once more, with the scenarios frozen, to rewrite its reasoning or state its disagreement.
4. The report prints the method's rating. Any remaining disagreement is printed beside it and, as in PR #14 today, blocks trading.

The prompt says the rating will be checked but does not list the cut-offs. PR #14 lists them, which gives the model a target to aim its numbers at.

If the upside cannot be computed, the manager's rating is shown as **"not checked against a valuation"**, with the reason and no price target. A failure in this step never loses the decision or stops the run.

### 5.3 Values look 12 months ahead

PR #14 requires a 12-month horizon and fixes the base-case EPS to the forecast. That leaves the multiple as the one free choice, so finding C can still happen. The fact sheet gains one line:

> If the P/E stays at today's level for 12 months and EPS grows as consensus expects ($3.11 to $3.60, +15.5%), one share would be worth $45.08. This is a reference, not a forecast. Multiplying an EPS by today's P/E on that same EPS only returns today's price.

If the base case still lands within 3% of price, the report says the valuation gives little signal.

## 6. Four separate assessments

Every report, the web page and the command line show these four lines first. MGM, using its real figures:

```text
Investment rating:     Sell
Valuation upside:      -19.4% (12 months)
Evidence confidence:   Low: trailing EPS differs from Yahoo's by 7.6%
Trading eligibility:   Blocked pending verification
```

| Assessment | Answers | Set by |
|---|---|---|
| Investment rating | Is it attractive for new money? | The method in section 5 |
| Valuation upside | How far is the 12-month value from price? | PR #14's scenario arithmetic |
| Evidence confidence | How far can the inputs be trusted? | Code, from the rules below |
| Trading eligibility | May anyone act on it? | PR #14's rules, unchanged |

No line changes another. A blocked stock still shows its rating, and a strong rating never unblocks a stock.

**Evidence confidence** replaces the model grading itself:

- **Low** if any of these is true: no upside could be computed; reporting periods are stale or do not match; revenue is disputed; the share count is unresolved; trailing EPS differs from Yahoo's by more than 5%; the critic found a critical error or its review is unreadable.
- **High** if none of those is true, a dated independent review agrees within 10%, trailing EPS is within 1%, the base multiple is inside the peer range, and the critic found nothing serious.
- **Moderate** otherwise.

On the data alone, the 20 test stocks would split into 9 Low and 11 Moderate. None can be High until a person has reviewed it.

**Trading eligibility** keeps every PR #14 restriction. Only the wording changes: PR #14 prints "DO NOT TRADE" for every blocked stock, including one that nobody has reviewed yet. That label is kept for an explicit restriction by the Portfolio Manager or the critic. Other blocks read "Blocked pending verification". The stored value stays `blocked`, and the one-word result returned to other programs stays `Unknown` unless the stock is eligible.

**Scoring.** PR #14 measures results only for eligible stocks. With no eligible stocks, nothing is ever scored and the cut-offs can never be calibrated. Ratings that passed through the method will be scored too, in a separate group that never mixes with eligible results.

## 7. Measured evidence

These go in the fact sheet, so every agent sees them, and in PR #14's `facts` record, so code reads numbers and not text. All come from Yahoo data the project already uses. No new package or key.

**Forecast change.** Change in the next-fiscal-year EPS forecast over 90 days. Scores +1 or −1 when it is at least 2% and the count of analysts revising up and down does not point the other way. Otherwise 0. Live runs only.

**Sector performance.** Return minus the sector fund's return over 63 and 126 trading days. Scores +1 or −1 when ahead or behind by at least 5 points in both. Otherwise 0. Uses the 11 SPDR sector funds plus SOXX (semiconductors), IGV (software) and KRE (regional banks).

The net of these two scores drives the one-step move in section 5.

**Peer multiples.** Code picks the peers, so the model cannot: same Yahoo industry, reporting in US dollars, between one fifth and five times the company's size, and the eight nearest in size. The fact sheet shows their names, the median and the middle half of the range.

- The Portfolio Manager still chooses the multiple. If its base multiple is outside the peers' middle half, it must name a measured difference, such as growth or margin. The report prints "outside peer range" with that reason.
- With fewer than four usable peers, the report says the comparison is not available.
- Peers do not count as PR #14's independent review, and they do not move the rating.
- Live runs only, at about nine extra free lookups per stock.

Why a check and not the answer: on the test stocks, the peer median applied alone would value MPWR 49% below its price and SLGN 43% above. Differences in growth and quality may explain much of such gaps. But the check is needed: of the six P/E-valued stocks with enough peers, the tool chose a base P/E outside the peer range for four, with no peer figures to look at.

| Coverage on the 20 stocks | Four or more peers |
|---|---:|
| Forward P/E | 14 |
| EV/EBITDA | 10 |

Limits: Yahoo offers price-to-book for banks but not price-to-*tangible*-book, so the bank comparison is approximate and labelled so. It has nothing suitable for REITs. Its EV/EBITDA uses trailing EBITDA.

## 8. Show the Research Manager the evidence

- Its prompt gains the four analyst reports, each marked as untrusted text.
- Before calling a figure unverified, it must look for it in the fact sheet and the four reports.
- It uses the same rating definitions as the Portfolio Manager, from one shared text.
- A missing report is shown as "not available".

## 9. A debate where both sides reply

The research debate runs at least two exchanges: bull, bear, bull reply, bear reply. The default becomes 2, and the web app and command line use the chosen depth or 2, whichever is larger. An explicit `TRADINGAGENTS_MAX_DEBATE_ROUNDS=1` is still honoured. PR #14's option for which side opens keeps working. The risk debate is unchanged.

## 10. Replay on the nine finished runs

The method applied to what the tool actually wrote. "Base case fixed" replaces the four restated base cases with the section 5.3 reference. It is an illustration only.

| Stock | Tool said | Upside | Evidence | PR #14 today | This method | Base case fixed |
|---|---|---:|---:|---|---|---|
| OLLI | Overweight | +1.5% | +1 | Hold | Overweight | Overweight |
| GBCI | Overweight | +1.5% | 0 | Hold | Hold | Hold |
| WTW | Hold | −2.7% | +1 | Underweight | Hold | Overweight |
| ORA | Overweight | +10.6% | 0 | No rating | Overweight | Overweight |
| SLGN | Overweight | +9.5% | 0 | Hold | Hold | Hold |
| MPWR | Overweight | +8.6% | +2 | Hold | Overweight | Overweight |
| MGM | Overweight | −19.4% | −2 | Sell | Sell | Sell |
| FHN | Overweight | +2.2% | 0 | Hold | Hold | Hold |
| MTSI | Overweight | +1.5% | +1 | Hold | Overweight | Overweight |

- PR #14's cut-offs alone give 6 Hold of 9. With the evidence step it is 4 Hold, 4 Overweight and 1 Sell.
- Agreement with the separate test ratings is 2 of 9. It was 5 of 9 for the tool as it stands, 4 for revision 1 and 0 for PR #14 alone.

That second line is a real cost. Those ratings are a yardstick, not the truth, and nine stocks on one date cannot settle which cut-offs are better. The case for this method is that every rating follows from stated numbers and can be scored later, **not** that it is proven more accurate.

## 11. How we will know it worked

Unit tests come first for every rule, and the full suite must pass. Then rerun all 20 stocks. Pass marks, fixed now:

1. A separate script recomputes every upside, rating and target, and all 20 match.
2. At least 18 of 20 stocks show an upside.
3. Every stock PR #14's rules would block is still blocked. PR #14's restriction tests pass unchanged. Only its rating cut-off test changes.
4. The Research Manager never calls a figure unverified when an analyst report contains it.
5. Where a forecast moved by 2% or more, the report says it has already happened.
6. Every base multiple outside the peer range has its reason printed.

**Investigation trigger, not a pass mark.** If more than 12 of 20 stocks share a rating, we look for the cause: restated base cases, missing evidence, or a market where most stocks really do look alike. We record what we find. No rating, cut-off or prompt changes because of the count alone.

Also reported: agreement with the separate ratings, with the nine stocks used for this design kept apart from the 11 unseen ones.

**Cost.** About $1.00 per run at list prices, so about $20 for all 20. Building and unit testing cost nothing in API credit.

## 12. Not in this design, and known limits

- Proof that the ratings make money. That needs months of outcomes.
- Writing the independent reviews. PR #14 requires a person to enter one per stock and date, and nothing in the app creates them. **Until someone does, every stock stays blocked.** Even with a review, the 13 of 20 test stocks with a data dispute would stay blocked.
- PR #14 treats a trailing EPS gap of more than 1% from Yahoo as a dispute. That blocks 11 of 20 stocks, and for 7 of them the gap is under 5%. This design leaves the rule alone, and PR #14's author should revisit it.
- Consensus forecasts are usually optimistic, so some upward lean may remain.
- Learning from outcomes, parallel analysts and position sizing.

## 13. Where the work lands

| File | Change |
|---|---|
| `dataflows/fact_sheet.py` | Currency repair, forecast change, sector performance, 12-month line |
| `dataflows/peers.py` (new) | Peer selection and multiples |
| `dataflows/valuation.py` | Method selection repairs |
| `validation.py` | The one rating function; compute the upside before checking proof |
| `integrity.py`, `reporting.py` | Evidence confidence, four assessments, remove the second copy of the cut-offs |
| `agents/schemas.py`, `agents/managers/portfolio_manager.py` | Field order, prompt, one second ask |
| `agents/managers/research_manager.py` | Reports, look-first instruction, shared definitions |
| `outcomes.py`, `evaluator.py` | Separate scoring group |
| `web/`, `cli/main.py`, `default_config.py` | Four lines, debate depth |

Build order: reconcile the branches (3), repair the valuation (4), measured evidence (7), rating method and four assessments (5 and 6), Research Manager (8), debate (9). Each is its own commit. The work goes up as one pull request into PR #14's branch, or into `main` if PR #14 has merged by then.

## 14. Calls for the owner to check

1. **PR #14's cut-offs become the only ones.** They give more Holds than revision 1 did: 4 of 9 against 3.
2. Code has the final say on the rating. The manager's disagreement is printed.
3. Evidence can move a rating by one step.
4. Peers check the multiple but do not set the rating.
5. No trading restriction is loosened, so every stock stays blocked until a person reviews it.

Left to the builder: function names, exact prompt wording, and how tests are arranged.

## Appendix: the locked comparison ratings

Recorded 2026-12-19 14:14 ET, before any of the 20 comparison runs. SHA-256 of the original file: `54489d2394bcc6d6c0edda00b1a3bcab1cf703741f54ca4b070805e4532f9871`. These are test labels made from price, valuation and forecast data only. They are not investment advice.

- **Buy:** WTW, MPWR, LFUS
- **Overweight:** OLLI, GBCI, SLGN, FHN, MTSI, PFGC, CSGP, KKR, PB
- **Hold:** CHH, CNM, GWW, MAR, NNN
- **Underweight:** ORA, MGM, RVTY

Not yet run: CHH, RVTY, PFGC, CNM, CSGP, GWW, LFUS, KKR, MAR, NNN, PB.
