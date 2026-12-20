# Analysis pipeline review and change plan

Date: 2026-12-14. Branch reviewed: `fix/policy-scope-and-debate` at `b7e8f68`.

## What this is

A review of the stock-analysis pipeline and a phased plan of recommended changes. It is based on:

- Two reports produced the same evening for two companies in the same industry (KLAC and LRCX, both 2026-12-14).
- A read of the code that produces them: `tradingagents/agents`, `tradingagents/graph`, `tradingagents/dataflows` (fact sheet, SEC, FRED, price data), `tradingagents/policy_store.py`, `web/` (server, evaluator, report writer), and the contents of `policy_memory/`.
- The evaluation log (20 logged runs) and saved cases.

The two reports are used only as evidence. Every change below is about how the pipeline treats any stock; none is specific to a ticker or sector.

Each phase is meant to become its own implementation plan under `docs/superpowers/plans/` once you choose to do it. This document is the spec those plans would work from.

Baseline: `python -m pytest tests/ -q` gives 856 passed, 2 skipped.

The test command written in `.claude/CLAUDE.md`, `rtk pytest tests/ -x -q`, prints "No tests collected" in this repo even when the tests pass (checked on `tests/test_fact_sheet.py`: plain `pytest` reports 21 passed, `rtk pytest` reports none collected). `rtk python -m pytest ...` reports correctly. Until the documented command is changed, a run of it proves nothing.

## Terms used

- **Fact sheet**: the block of figures built in code at the start of a run and given to every agent (`tradingagents/dataflows/fact_sheet.py`).
- **Lane**: the subject one analyst is responsible for (technicals, news and macro, fundamentals, sentiment).
- **Scenario value**: bear, base and bull prices, each a valuation multiple times an earnings figure, weighted by probability.
- **Base-case convention**: the rule for what "nothing changes" means in the base scenario, that is, which multiple is held constant and which year's earnings it is applied to.
- **Standing rules / policies**: the approved rules in `policy_memory/policies/` that are added to every agent's prompt.
- **Critic**: the Report Critic agent that reviews a finished run and proposes new rules.
- **Run bundle**: a single machine-readable file per run holding the inputs, outputs and settings (proposed below; it does not exist yet).

## 1. What the two reports show

| | KLAC | LRCX |
|---|---|---|
| Setup | About 55% below the 52-week high, price below all moving averages, revenue growth accelerating | About 60% below the high, price below all moving averages, revenue growth accelerating |
| Final rating | Hold | Overweight |
| Base-case convention used | Next fiscal year's multiple times next fiscal year's earnings, which is today's price by construction (about 0%) | This fiscal year's multiple times next fiscal year's earnings (+27.7%) |
| Scenario models in the report | Market analyst, News analyst and Fundamentals analyst each built one | Market analyst built one ($188.88, on FY27 earnings); Fundamentals analyst built another ($209.0, on FY28 earnings) |
| Analyst-level calls | All Hold | Market analyst Hold, Fundamentals analyst Buy |
| Net cash used | One figure | Three: $1.47, $2.96 and $2.95 per share; the Trader quoted the stale $1,844.6M |
| Headline number drift | $138.88 (+2.6%) through the analyst and debate stages, $133.04 (below entry) in the final decision | Research Manager cites both "+8.2%" and "+27.7%", which come from two different models |
| Company guidance | Found | Reported as "no outlook section" |
| Fed policy rate | "Hike delivered 10 Dec, confirmed in FRED" | "The December step is not yet in FRED" |
| Length and time | 3,970 lines of text, 15 min 30 s | 4,494 lines, 16 min 43 s |

The most important row is the base-case convention. If the conventions are swapped, the answers swap:

- KLAC under the convention LRCX used: 23.4 × $7.08 − $0.95 = $164.72, which is +21.7% (reported: −0.8%).
- LRCX under the convention KLAC used: 14.3 × $12.21 + $2.96 = $177.56, which is +1.8% (reported: +27.7%).

Under one consistent convention the two look almost the same. Using a 12-month-forward earnings figure (a time-weighted blend of the two fiscal years, 54% this year and 46% next on 14 December for a June year end), holding today's multiple on that figure, and conservatively assuming no growth beyond the second year: KLAC is about +11% and LRCX about +13%. These are my arithmetic on the consensus figures in the reports, shown to illustrate the point, not as valuations.

So the difference between Hold and Overweight came mostly from which convention each run happened to pick, not from the companies.

### A third report (added later on 2026-12-14)

A report for GCT, a company in a different industry, was produced the same evening. It ran on the code as it was before Phase 0: the web server had been started before the edits and does not reload code (`web/__main__.py:39`, `reload=False`). It therefore says nothing about whether the Phase 0 changes work. It does repeat the findings above on a third company, and it adds six new ones (3.1 items 8 to 11, 3.3 item 10, 3.4 item 5).

| | GCT |
|---|---|
| Final rating | Hold |
| Valuation headlines in the report | Six, from −5.7% to +13.9% against the price, from four agents |
| Buy test | "+4.0%, less than 1 ATR": again a 12-month figure against a one-day figure |
| Horizon | Fundamentals analyst 12 months; Portfolio Manager 3–6 months |
| Company guidance | Fact sheet: "no outlook section". The company had given fourth-quarter revenue guidance; it reached the run only through a news item |
| Net cash or debt | Fact sheet: "net debt $58.1M". The company has no borrowings and $417.3M of cash and short-term investments |
| Industry label | Vendor: software infrastructure. SEC industry code: catalogue and mail-order retail |
| Length and time | 5,050 lines; the final decision starts at line 4,733; 15 min 18 s |

## 2. Root causes

**A. Numbers that should be computed once in code are improvised by the agents.** The valuation method, the scenario arithmetic, the macro readings and the dates of technical events are all chosen or derived by language models, differently in each run and by each agent.

**B. Everything passed between steps is prose.** The fact sheet is returned as a text block (`fact_sheet.py:434`), and every report, plan and decision in the run state is a string (`agents/utils/agent_states.py`). Nothing downstream can check a number in code, so checking is left to another language model reading several thousand lines.

**C. The learning loop grades writing, not results.** New rules come from the critic's opinion of how a report was written. Whether a call made or lost money is never recorded, and the critic's own machine-readable output turns out to be unreliable (section 3.5).

## 3. Findings

### 3.1 Data bugs in the fact sheet

1. **Latest balance sheet skipped for companies whose quarters do not end on a month end.** `fact_sheet.py:156-160` keeps vendor balance-sheet columns dated on or before the SEC period end. The SEC period end for a 52/53-week fiscal calendar is a date such as 27 September, while the vendor labels the same quarter 30 September, so the newest quarter is dropped and the previous one is used. Reproduced offline: period end 2026-09-27 with a vendor column 2026-09-30 selects 2026-06-30 and gives net cash $1,844.6M instead of $3,702.0M. This makes net cash, share count, market capitalisation and enterprise value three months stale for every company on that kind of calendar. The tests only use month-end dates.
2. **"No outlook section" covers two different failures.** When the press-release exhibit cannot be located, `sec_edgar.py:469-470` returns an empty outlook, and `fact_sheet.py:357-362` then reports "no outlook section in the earnings release". The same message appears when the exhibit was read but no heading matched (`sec_edgar.py:404-425` needs a line of 60 characters or fewer ending in "outlook" or "guidance"). I could not tell from the report alone which one happened for LRCX; that should be the first thing checked against the real filing.
3. **Release text is cut in the middle of the figures.** The headline is capped at 400 characters (`sec_edgar.py:428`), which dropped the reported non-GAAP earnings per share in the KLAC run ("truncated after non-GAAP diluted EPS"). The outlook is capped at 3,000 characters with no sentence boundary (`sec_edgar.py:91`, `:424`).
4. **Margins are missing.** The fact sheet has no gross or operating margin, so one analyst wrote "cannot test whether this is margin pressure" while another had the margins from a tool.
5. **Consensus periods are unlabelled.** Estimates are passed through as "0y" and "+1y" (`fact_sheet.py:382-392`), and the agents work out which fiscal year each one is.
6. **Price history is dividend-adjusted but not described as such.** `stockstats_utils.py:201` downloads with `auto_adjust=True`. One report stated the closes were "as-reported, not adjusted".
7. **Historical runs see today's vendor figures.** `y_finance.py:333-336` ignores the run date, so a backdated run gets today's price ratios and forward earnings from the fundamentals tool. The fact sheet already guards against this; the tool does not.
8. **A stale earnings release can be taken as the latest** (third report). `latest_earnings_release` chose the newest 8-K whose EDGAR index entry lists Item 2.02. The index entry for GCT's third-quarter release, filed 2026-11-05, lists only Item 9.01, although the filing itself says Item 2.02. The tool therefore used the second-quarter release from August. With the Phase 0 exhibit fix, that release's outlook, which is guidance for a quarter already reported, would have been quoted as current. Fixed in 0.13.
9. **Lease obligations are reported as debt** (third report). The vendor's "Total Debt" includes lease obligations; for GCT all $475.4M of it is leases. The fact sheet subtracted it as debt and printed "net debt $58.1M". The Research Manager, the Portfolio Manager and the critic then treated an "opaque debt structure" as a risk, and the critic made it the first thing to verify before trading. Enterprise value was overstated by the same amount for use with cash-flow figures that are already after lease payments. This affects every company that leases its premises. Fixed in 0.14.
10. **The industry label comes from one vendor and can be wrong** (third report). The vendor classes GCT as "Technology / Software – Infrastructure"; its SEC industry code is 5961, catalogue and mail-order retail. Rule scope tags are derived from the vendor label alone (`policy_store.py:82-89`), so a rule scoped to software, about evidence for AI and product-adoption claims, was applied to a furniture marketplace. The SEC code is in data the tool already fetches and is not used.
11. **The calculated-billings table is printed for every company that reports any deferred revenue** (third report; the `_billings_table` call in `_sec_section`). GCT's deferred revenue is 1.3% of quarterly revenue, so billings equal revenue. The Research Manager still set a monitoring trigger on "billings growth".

### 3.2 Valuation

1. **No fixed method.** Nothing in code says which earnings year, which multiple, or what the base case means. Section 1 shows the effect.
2. **Multiples are assumptions with nothing to anchor them.** No history of the company's own multiple and no peer figures are fetched. Both reports say so ("13x is an assumption, not a historical average"; "peer comparison not available").
3. **The buy test compares a 12-month figure with a one-day figure.** Rule `ARITHMETIC-INCONSISTENCY-E2934768` says not to allocate unless scenario value is "meaningfully above entry". Agents turn that into "the 12-month weighted upside is about one day's average range", which compares different time spans. Average true range belongs in stop distance and position size.
4. **No run-level time horizon.** The Portfolio Manager chose "3–6 months" for one run and "12 months" for the other (`agents/schemas.py:287-290` makes it an optional free-text field).
5. **Rating words do not fit what the system knows.** "Overweight" is relative to a holding the system has no knowledge of. Each report then explains twice over what it means for a holder and for a new buyer.

### 3.3 Agent lanes and prompts

1. **Only the Fundamentals analyst is told to stay in its lane** (`analysts/fundamentals_analyst.py:31-33`), and in the LRCX run it did. The Market analyst's prompt (`analysts/market_analyst.py:25-57`) has no such limit, and since every agent receives the whole fact sheet and every rule (`agents/utils/agent_utils.py:212-237`), it writes a full investment note with its own valuation. The News analyst does the same.
2. **Every analyst is told to prefix a "FINAL TRANSACTION PROPOSAL: BUY/HOLD/SELL"** (`market_analyst.py:67-68`, and the same wording in the other three analyst files). This is left over from the original project. It is why one report carries three different calls before the debate starts.
3. **Analysts report gaps that are another analyst's job.** The Market analyst writes "news feed not fetched; no explanation for the 5 November fall" while the News analyst explains that day.
4. **Hold is the instructed fallback for poor data** (`managers/research_manager.py:48`, `:52`; `managers/portfolio_manager.py:52`). This contradicts the approved rule `CONSOLIDATED-C03`, which says missing data is not a reason to default to Hold.
5. **The Research Manager is asked to audit the analyst reports but is only given the debate** (`research_manager.py:33-38`, `:56-57`).
6. **The Trader is told to anchor on the analysts' reports but is only given the Research Manager's plan** (`trader/trader.py:33-48`). In the LRCX run it described quarterly growth as "TTM revenue +54.4%" and the Portfolio Manager repeated it.
7. **Debaters receive the debate twice.** Each turn gets the full history and the speaker's own history and the opponent's last turn again (`researchers/bear_researcher.py:58-59`, same in the others), on top of four full reports, the fact sheet and the rules.
8. **Reports cite rule numbers** ("per rule 13/22") dozens of times. The numbers depend on load order and mean nothing to a reader.
9. **Length is requested.** "Write a very detailed and nuanced report" (`market_analyst.py:54`) and similar wording in the sentiment schema.
10. **In the first risk round a seat is asked to answer seats that have not spoken** (third report). The Conservative seat's first turn began by noting that the Neutral seat had given "just a placeholder".

### 3.4 Decision output and checks

1. **The scenario table is free text** inside one string field (`agents/schemas.py:248-282`), so code cannot check the arithmetic, the weights or the inputs. The "Verified Facts" table in the final decision is retyped by the model rather than printed from the fact sheet.
2. **An unreadable rating silently becomes "Hold"** (`agents/utils/rating.py:28`, `:48`).
3. **Web runs leave no machine-readable record.** The web path (`web/server.py:183-231`) streams the graph itself and never calls `_log_state`; and `_log_state` (`graph/trading_graph.py:589-625`) omits the critic's review, the fact sheet and the rules that were injected. A run cannot be replayed or compared later.
4. **Three entry points repeat the post-run steps** (library, command line, web), which is how item 3 happened.
5. **A report does not say which code produced it** (third report). The GCT report looked like a test of the Phase 0 changes and was not. Nothing in the report or the case file records the commit, whether there were uncommitted changes, or when the server process started.

### 3.5 Critic, rules and outcomes

1. **Outcomes are never recorded.** `web/evaluator.py:136` writes an empty `outcomes` and three review dates. Nothing reads them. Of the 21 saved cases, 18 have a review date that has already passed.
2. **The stored action comes from the critic, not the Portfolio Manager** (`web/evaluator.py:129`). It is blank in 4 of 20 logged runs.
3. **The critic's machine-readable block copies its own example.** The prompt contains a sample with `overall_verdict: needs_revision` and `confidence_in_report: 2` (`critics/report_critic.py:134-135`). In the log, confidence is 2 in all 16 runs that parsed, and the verdict is `needs_revision` in 13 of them. Four of 20 runs did not parse at all.
4. **The critic misreads and misses things.** In the LRCX run it rated a difference between one debater and the final decision as a critical contradiction, and said a 25–30% position size was "not adopted" when the final decision adopted it. In the KLAC run it found no critical contradictions and did not mention that the headline value had moved from above the entry price ($138.88) to below it ($133.04).
5. **The rule loop leans toward caution.** Of 116 logged errors, 74 name the bull researcher or the aggressive risk seat, the two seats whose job is to argue for buying. Two name the bear and one names the conservative seat. Some of that is probably deserved, since those seats are the ones prompted to make claims. But the rules written from those errors are given to every agent, and nothing in the loop looks for caution that the evidence does not support.
6. **Outcome scoring that does exist uses a five-day return** (`graph/trading_graph.py:335-340`) and only runs for the ticker being analysed again (`:384-426`). A five-day result for a 12-month thesis is noise, and it is fed back to the Portfolio Manager as a lesson.
7. **`policy_memory/` is not under version control** (`.gitignore:233`), so there is no record of which rules were active for a given run.

### 3.6 Report layout

1. **The decision is at the end.** In a 4,494-line report the final decision starts at line 4,174.
2. **Debates are printed one speaker at a time**, three bull turns and then three bear turns (`web/server.py:337-365`), so the exchange cannot be followed.
3. **Turns run together.** Each turn is appended as `"\n" + "Bear Analyst: " + text` (`bear_researcher.py:69` and the other four debaters), so a turn that begins with a heading prints the heading marks as text in the middle of a line.

### 3.7 Consistency between runs

1. **Macro data is fetched ad hoc.** The alias table has only the monthly effective rate (`dataflows/fred.py:37-72`); one run asked for the daily target-rate series by its raw name and the other did not, which produced the two opposite statements about the December rate change.

### 3.8 Speed

1. **Analysts run one after another although they do not depend on each other** (`graph/setup.py:115-135`).
2. **Per-step time and token use is not saved**, so the slow steps are not known.

### 3.9 Web server

1. **Policy approval can be triggered from another site.** `POST /api/policies/{id}/approve`, `/reject` and `/api/stop` take no body, so a page open in the same browser can send them to the local server. Approval is the human check on rules that are then added to every prompt.
2. **`policy_id` is used as a file name without checking it** (`web/evaluator.py:230`, `:249`). On Windows a backslash in that part of the address reaches outside the candidates folder.

Both need the server to be running locally and are low to moderate in severity, but the project rules require path components to be validated.

## 4. Change plan

Phases are ordered so that each builds on the one before. Phase 0 items are independent of each other and of everything else.

### Phase 0 — Correctness fixes (small, independent)

**Status (2026-12-14): all twelve items implemented and tested, not yet committed.** One finding changed item 0.2: on the LRCX run the release had a plain "Outlook" heading; the tool never found the press-release file, because it guessed the exhibit from its file name. Checked against the latest earnings 8-K of 36 large filers, the name guess missed 7. The fix reads the filing's own document list (type EX-99.1) and keeps the name guess as a fallback; heading detection was widened as well.

| # | Change | Files | Done when |
|---|---|---|---|
| 0.1 | Match the vendor balance-sheet column to the SEC period end within 7 days, not "on or before" | `dataflows/fact_sheet.py` | A test with period end 27 Sep and vendor label 30 Sep picks the September column; existing tests pass |
| 0.2 | Report "press-release exhibit not found" separately from "no outlook heading found"; then widen heading detection using saved copies of real releases that failed | `dataflows/sec_edgar.py`, `fact_sheet.py` | Two distinct gap messages; fixture tests for at least five release layouts, including a table-style guidance block |
| 0.3 | Cut release text at a sentence end and mark it as shortened; raise the headline cap so reported results are not cut | `dataflows/sec_edgar.py` | No quoted block ends mid-sentence in tests |
| 0.4 | Unreadable rating returns "Unknown", and the report headline says so | `agents/utils/rating.py`, callers | Test: text with no rating gives "Unknown", never "Hold" |
| 0.5 | Remove the "FINAL TRANSACTION PROPOSAL" instruction from the four analyst prompts | `agents/analysts/*.py` | Prompt tests assert the phrase is absent for analysts and still rendered for the Trader |
| 0.6 | Remove "use Hold when data quality is low" from the Research Manager and Portfolio Manager prompts; poor data lowers confidence and size instead | `agents/managers/*.py`, `agents/schemas.py` | Prompt tests; wording agrees with `CONSOLIDATED-C03` |
| 0.7 | Separate debate turns with a blank line and a heading | five debater files | A turn starting with a heading renders as a heading |
| 0.8 | Tell agents to apply the rules without citing rule numbers | `policy_store.py` (block header) | Header text test |
| 0.9 | Validate `policy_id` against `^[A-Z0-9-]{1,64}$`; require a same-origin check on approve, reject and stop | `web/server.py`, `web/evaluator.py` | Tests: an id with a path separator is rejected; a request with a foreign `Origin` is rejected |
| 0.10 | State in the fact sheet that prices are adjusted for splits and dividends | `dataflows/fact_sheet.py` | Line present |
| 0.11 | Start recording outcomes now (see 4.1), because results take months to accumulate | `web/evaluator.py` | Every case past a review date has an outcome |
| 0.12 | Change the documented test command to `rtk python -m pytest tests/ -x -q` | `.claude/CLAUDE.md` | The documented command reports the real pass count |
| 0.13 | Choose the earnings release by what the filing says, not only by the index: open a newer 8-K that carries an exhibit and accept it if its text names Item 2.02; never quote a release filed on or before the end of the latest reported quarter | `dataflows/sec_edgar.py`, `fact_sheet.py` | Tests: a release indexed under Item 9.01 only is found; an unrelated 8-K with an exhibit is passed over; an out-of-date release is reported as a gap and not quoted |
| 0.14 | Separate lease obligations from borrowings. Net cash and enterprise value are stated before leases, with the lease-inclusive figures beside them | `dataflows/fact_sheet.py`, `agents/critics/report_critic.py` | Tests: a company whose vendor "Total Debt" is all leases shows net cash; a company with no lease row prints what it printed before |
| 0.15 | Print calculated billings only when deferred revenue is a material share of quarterly revenue; otherwise one line saying billings and revenue are the same | `dataflows/fact_sheet.py` | Test: deferred revenue at 1% of revenue gives no billings table |
| 0.16 | Show the SEC industry code beside the vendor's sector and industry and flag a disagreement. Suggested: when the two disagree, do not apply rules scoped to the vendor's industry | `dataflows/sec_edgar.py`, `fact_sheet.py`, `policy_store.py` | The fact sheet shows both labels; test: a company whose labels disagree does not receive rules scoped to the vendor's industry |

**Added after the third report (2026-12-14):** 0.13 and 0.14 are implemented and tested, not yet committed. 0.15 and 0.16 are not started.

### Phase 1 — Structured facts and one valuation frame

Goal: every run, for every stock, gets the same valuation method, computed in code.

1.1 **Fact sheet returns data as well as text.** `build_fact_sheet` returns a dictionary of figures and the rendered text. The dictionary goes into the run state next to the text. Add to it: gross and operating margin by quarter (from SEC data), consensus periods labelled with their fiscal period end dates, and the current multiples (trailing GAAP price-to-earnings, price to each consensus year, enterprise value to revenue, free-cash-flow yield).

1.2 **New module `tradingagents/dataflows/valuation.py`** that takes the dictionary and produces a "valuation frame":

- Twelve-month-forward earnings (time-weighted blend of the two consensus years) and the multiple on it.
- The base-case convention, fixed in code and printed in plain words: today's forward multiple held constant, applied to forward earnings one year from now. Where the vendor gives no third year, state the assumption used.
- The company's own multiple over the last five years (low, median, high, where today sits), computed from SEC earnings or revenue and price history.
- A function that turns scenario inputs (multiple, earnings figure, probability) into prices, a weighted value, upside, downside and a reward-to-risk ratio, and rejects probabilities that do not sum to 100%.

1.3 **A numeric buy test in configuration**, replacing the "meaningfully above entry" rule: for example, expected return over the horizon at or above a set hurdle, and reward-to-risk at or above a set ratio. Average true range stays in stops and sizing. Retire rule `E2934768` once this exists.

1.4 **One horizon per run**, set in configuration (`decision_horizon_months`), given to every agent and used by outcome scoring.

1.5 **Guard the fundamentals tool in backdated runs** the same way the fact sheet is guarded.

Done when: two runs of the same ticker on the same day print identical frames; two different tickers can be compared on the same line; a stock that has split inside the five-year window gives a continuous multiple history (KLAC split 10-for-1 in June 2026, so price history is adjusted while SEC per-share figures before the split are not).

Optional, later: fetch the same multiples for a small peer group. This costs several extra data calls per run.

### Phase 2 — Lanes, prompts and context by role

2.1 Give the Market and News analysts the same kind of lane restriction the Fundamentals analyst has. Technicals: price, trend, momentum, volatility, levels. News: events and macro. Neither values the company or builds scenarios. An analyst does not report on data outside its lane.

2.2 `get_instrument_context_from_state` takes a role. Each role receives the fact-sheet sections it needs. Policies gain an optional `roles` field and are filtered by it; valuation rules go to the Fundamentals analyst, researchers, managers and risk seats only.

2.3 Scenarios are built in one place. The Fundamentals analyst proposes the scenario inputs; later agents may change inputs and must say which and why. Code does the arithmetic (Phase 1).

2.4 Debaters argue; they do not issue a transaction proposal. Each turn receives the opponent's last turn and a short list of points already made, not the full history twice. A seat is not asked to answer a seat that has not yet spoken.

2.5 Give the Research Manager and Trader what their prompts say they have: the analysts' summary tables and the fact dictionary.

2.6 Word limits per role, and replace "very detailed" wording with "concise; lead with the conclusion".

Done when: no analyst section contains a transaction proposal, a scenario table (other than Fundamentals) or another lane's analysis; report length is under about a third of today's; prompt tests cover each role's inputs.

### Phase 3 — Structured decision, checks in code, run bundle

3.1 **Decision schema.** `PortfolioDecision` (and `ResearchPlan`) carry scenarios as a list of typed rows, plus: action for a new buyer, action for an existing holder, position size as a share of normal, entry trigger, technical invalidation price, fundamental invalidation, horizon and confidence. The five-level rating stays for compatibility and is defined in terms of the two actions.

3.2 **Code prints what code knows.** The "Verified Facts" table and the scenario table are rendered from the fact dictionary and the valuation function, not typed by the model.

3.3 **Validators** (`tradingagents/validation.py`) run after the Portfolio Manager: probabilities sum to 100%; scenario inputs exist in the fact dictionary; stop is on the right side and classed against average true range; horizon equals the run horizon; and a "what changed" line comparing the Research Manager's and Portfolio Manager's scenario values. Results go into the report and the bundle.

3.4 **Run bundle.** One function, used by the library, command-line and web paths, writes a file per run with the fact dictionary, valuation frame, rule ids injected, model settings, every section, the structured decision, validator results, and time and tokens per step. The bundle and the report header also carry the code version: the commit, whether there were uncommitted changes, and when the server process started.

Done when: a scenario arithmetic error or a changed headline value cannot reach the report without a validator line; every run from every entry point leaves a bundle.

### Phase 4 — Grade on outcomes; rework the critic

4.1 **Outcome job.** For each case past a review date: price change, change against the benchmark, largest fall, whether the invalidation price or the target was reached. Store the Portfolio Manager's structured decision in the case, not the critic's reading of it. Replace the five-day scoring with the same job, for all tickers.

4.2 **Scoreboard** in the web interface: results by rating, by confidence, by critic verdict, and whether outcomes fell inside the bear-to-bull range.

4.3 **Critic output as a typed schema**, using the same structured-output helper the managers use, with no sample values in the prompt.

4.4 **Narrow the critic's job.** Mechanical checks move to the validators. The critic reviews reasoning: causes claimed without a source, evidence left out, unexplained changes between steps. It is asked to flag unsupported caution as well as unsupported optimism, and it reads the bundle's structured parts and summaries rather than the whole transcript.

4.5 **Rules carry a role and a record.** Each run stores the rule ids it used, so rules can later be compared against outcomes and retired on evidence.

Done when: all critic outputs parse; verdict and confidence vary between runs; every due case has an outcome; the scoreboard shows results by rating.

### Phase 5 — Report layout and shared macro data

5.1 **Decision first.** Page one is a summary printed by code: the two actions, size, levels, scenario table, weighted value, key facts, validator warnings and critic verdict. Then the Portfolio Manager's reasoning. Analyst reports and debates follow as appendices.

5.2 **Debates in order**, turn by turn.

5.3 **Macro snapshot built in code** once per date and cached: a fixed list of series including the policy target range, with latest value, date and change. Every run on the same date receives the same snapshot.

5.4 Optional: a list of the largest daily moves with dates and volume, with same-day headlines attached where the news source has them.

Done when: the decision and its numbers are on the first page; two runs on one date quote the same macro figures.

### Phase 6 — Speed

6.1 Use the per-step timings from the bundle to find the slow steps before changing anything.

6.2 Run the four analysts side by side. They share one message list today, so each needs its own. This changes the graph wiring, which the project rules say needs adversarial review.

## 5. Decisions needed from you

1. **Buy test** (Phase 1.3): which measure and what threshold. Suggested starting point: expected return over the horizon of at least 15% and reward-to-risk of at least 2 to 1, both in configuration. Any threshold is a judgement.
2. **Horizon** (Phase 1.4): 12 months is the natural default for valuation on consensus earnings. A shorter horizon would shift weight toward technicals.
3. **Headline wording** (Phase 3.1): keep the five-level rating as the headline, or lead with the two actions (new buyer, existing holder). Suggested: lead with the two actions.
4. **Your position as an optional input**: if the web form could take "I hold this / I do not", reports would stop covering both cases. Not included above.
5. **Peer multiples** (Phase 1, optional): more context for a few extra data calls per run.
6. **Parallel analysts** (Phase 6.2): a few minutes saved for a change to the graph.

## 6. What to avoid

- Adding more standing rules for things code can compute. Several approved rules are about arithmetic or how to build a scenario (for example `CONSOLIDATED-C07` and the two `ARITHMETIC-INCONSISTENCY` rules); Phases 1 and 3 make them unnecessary.
- Rules or prompt wording that mention a ticker, sector, price or date.
- Removing a layer of the decision flow. Every change above keeps Analysts → Researchers → Trader → Risk seats → Portfolio Manager.

## 7. Overall measures of success

- Same ticker, same date, run twice: identical fact sheet, valuation frame and macro snapshot. Any difference in rating traces to a stated input (a multiple or a probability).
- Two tickers on one date are comparable on one line.
- The decision and its numbers are on page one; the report is about a third of today's length.
- Every critic output parses and the verdicts vary.
- Every case past a review date has an outcome, and there is a results table by rating.
- The test suite stays green, with new tests for each item.

## 8. Not reviewed

- `tradingagents/llm_clients/` and `cli/` beyond how they call the graph.
- The web front end (`web/frontend/`).
- `flight_tracker/`, `land_tracker/`, `ibd-profile/` and the scripts that belong to them; they are unrelated to stock analysis.
- The memory log under the home folder (`~/.tradingagents/`); I did not open it.
- How the report tables look in the PDF. The text extracted from them was jumbled, which may be the extraction and not the PDF.
- Whether the missing LRCX guidance was an exhibit that was not found or a heading that was not matched (see 3.1 item 2).
