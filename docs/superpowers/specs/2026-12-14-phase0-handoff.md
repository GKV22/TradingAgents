# TradingAgents — status handoff after Phase 0

Date: 2026-12-14. Repo: `C:\Users\geoff\GitHub\TradingAgents` (a personal fork of TauricResearch/TradingAgents).

## How to use this document

This is a status brief for any LLM or person picking up work on this repo. It says what was changed on 2026-12-14, what the code now does differently, and what is still to do.

- It is a snapshot. Check the repo before relying on a line number or a "not yet committed" statement.
- The full review and plan it refers to is [2026-12-14-analysis-quality-review.md](2026-12-14-analysis-quality-review.md) (called "the plan" below). This brief repeats what you need from it; read the plan for the evidence behind each finding.
- Everything here applies to any stock. Do not add changes, rules or prompt wording that name a ticker, sector, price or date.

## 1. The project in brief

A multi-agent stock analysis pipeline built on LangGraph. One run analyses one ticker on one date and produces a report (PDF from the web interface).

Order of the agents, which must not be changed or skipped:

1. **Analysts** (Market, News, Fundamentals, Sentiment) each write a report using data tools.
2. **Researchers** (Bull, Bear) debate; the **Research Manager** judges and writes a plan.
3. The **Trader** turns the plan into a transaction proposal.
4. **Risk seats** (Aggressive, Conservative, Neutral) debate; the **Portfolio Manager** gives the final decision and a rating (Buy, Overweight, Hold, Underweight, Sell).
5. The **Report Critic** reviews the finished run and proposes new rules.

Terms used below:

- **Fact sheet**: a block of figures built in code at the start of a run (price, balance sheet, guidance, consensus) and given to every agent. Code: `tradingagents/dataflows/fact_sheet.py`.
- **Standing rules** (also "policies"): rules a human has approved, stored as YAML in `policy_memory/policies/`, added to every agent's prompt. Candidates wait in `policy_memory/candidates/` until approved or rejected in the web interface.
- **Case**: one JSON file per finished web run in `policy_memory/cases/`, holding the decision text and three review dates (30, 90 and 365 days after the run).
- **Outcome**: what the share price did between the run date and a review date.

Where things live:

| Area | Path |
|---|---|
| Agents and prompts | `tradingagents/agents/` |
| Graph wiring | `tradingagents/graph/` |
| External data (the only place to add a data source) | `tradingagents/dataflows/` |
| LLM clients | `tradingagents/llm_clients/` |
| Standing-rule loading | `tradingagents/policy_store.py` |
| Web server, run evaluation, report writer | `web/server.py`, `web/evaluator.py`, `web/report_writer.py` |
| Rules, candidates, cases, evaluation log (not in version control) | `policy_memory/` |
| Tests | `tests/` |

## 2. Current state

| | |
|---|---|
| Branch | `fix/policy-scope-and-debate` |
| Last commit | `b7e8f68` |
| Phase 0 changes | **In the working tree, not committed.** 27 tracked files modified, 6 new files (4 test files, the plan, this brief). This includes two fixes added after a third report (0.13 and 0.14 in section 5) |
| Tests | `rtk python -m pytest tests/ -x -q` gives **931 passed, 2 skipped** (before Phase 0: 856 passed, 2 skipped). The 2 skips are missing optional packages (`fitz`, `langchain_aws`) |
| Type check | **Not run.** `mypy` is not installed in the system Python or `.venv` |
| Live run | **Not done on the new code.** A third report (GCT, 2026-12-14) was produced after the edits but by the old code, because the web server had been started earlier. It shows rule-number citations and analyst proposal lines, which the new code removes |
| Web server | **Does not reload code** (`web/__main__.py`, `reload=False`). Stop and restart `python -m web` after any code change, or the next report comes from the old code. Until it is restarted, the cross-site check (0.9) and outcome recording (0.11) are not active either |
| Review | The author re-read the whole diff. No independent reviewer has looked at it |

## 3. Working rules for this repo

From the owner's instructions and the project's `.claude/CLAUDE.md`:

- Every ticker symbol must be validated before it is used in a file path, query or API call (`safe_ticker_component` in `tradingagents/dataflows/utils.py`).
- API keys come from environment variables only (`os.getenv`). Never write one into a file. SEC requests need `SEC_EDGAR_USER_AGENT` set.
- New data sources go in `tradingagents/dataflows/` only.
- Changes to graph wiring (`tradingagents/graph/`) need an adversarial review first.
- Check a package's exact name on PyPI before installing it.
- Write the failing test first, then the code. Run the full suite before saying a change is done.
- Smallest change that does the job. Nothing speculative.
- Do not commit, push, create a branch or switch branch unless the owner asks. The owner chose to keep this work on `fix/policy-scope-and-debate`.
- Stay inside the repo folder. Do not read or write the home folder (including `~/.tradingagents/`) without asking.

Things that will trip you up:

- `rtk pytest ...` prints "No tests collected" here even when tests pass. Use `rtk python -m pytest tests/ -x -q` (or plain `python -m pytest`).
- The repo has `core.autocrlf=true`. Most working files have Windows line endings (CRLF). Keep each file's existing line endings when you edit it, or git shows whole-file changes.
- `policy_memory/` and `.claude/` are in `.gitignore`. Changes there are local to this machine.
- Python 3.13 on Windows 11.

## 4. Why Phase 0 was done

The owner supplied two reports produced the same evening for two similar companies. One ended Hold and the other Overweight, mostly because each run chose a different valuation method. The review found three root causes:

- **A.** Numbers that should be computed once in code are improvised by the agents.
- **B.** Everything passed between steps is prose, so nothing can be checked in code.
- **C.** The learning loop grades how a report is written, not whether the call made money.

Phase 0 is the set of small, independent correctness fixes. It does not address the root causes; Phases 1 to 6 do (section 9).

## 5. What Phase 0 changed

Line numbers are as of 2026-12-14 and may move.

### 0.1 Latest balance sheet was skipped for some fiscal calendars

- **Problem.** A company on a 52/53-week fiscal year has a quarter end such as 27 September in SEC data, while the price-data vendor labels the same quarter 30 September. The code kept only vendor columns dated on or before the SEC date, so it dropped the newest quarter and used figures three months old (net cash, share count, market value).
- **Change.** `tradingagents/dataflows/fact_sheet.py`: new constant `_PERIOD_LABEL_TOLERANCE = timedelta(days=7)`. In `_balance_section` the cutoff is now the SEC period end plus 7 days.
- **Now.** A vendor column up to 7 days after the SEC period end counts as the same quarter. A later quarter is still excluded.

### 0.2 Company guidance was reported missing when it was not

- **Problem.** The fact sheet said "no outlook section in the earnings release" for two different failures: the press release file was never found, or it was read and no heading matched.
- **What was found.** For the run that prompted this, the release had a plain "Outlook" heading. The tool never found the file, because it guessed which file was the press release from its name. Checked against the latest earnings filing of 36 large companies on sec.gov, the name guess missed 7.
- **Change.** `tradingagents/dataflows/sec_edgar.py`:
  - New `_exhibit_from_document_list(base, accession)` reads the filing's own document list (`{accession}-index-headers.html`) and picks the document declared as type `EX-99.1` (or `EX-99.01`, else the first `EX-99`). `latest_earnings_release` calls it first and falls back to the old name guess.
  - The dictionary returned by `latest_earnings_release` has a new key `"exhibit"`: the file name, or `None` when no release was located.
  - Heading detection is now `_outlook_start`, which tries three rules in order: a short line ending in "outlook" or "guidance" below the opening paragraph; a short line containing either word as a whole word (for example "CFO Outlook Commentary", "Guidance for Q3 FY 2027") below the opening paragraph; then the old rule anywhere, bullets included. Helper: `_is_outlook_heading(line, loose=False, bullets=False)`.
- **Change.** `fact_sheet.py` `_guidance_section` now writes one of two gap messages: "the earnings press release (Exhibit 99.1) could not be located in the 8-K, so its guidance was not read — a lookup gap in this tool…" or "the earnings release was read but no outlook or guidance heading was found…". Both end by telling agents to treat guidance as unknown, not as silence or a bad sign.
- **Still missed.** Releases that use the word "targets" for guidance, and releases that give the outlook in running prose with no heading.

### 0.3 Release text was cut in the middle of the figures

- **Problem.** The headline was capped at 400 characters, which cut off reported earnings per share. The outlook was cut at 3,000 characters wherever that fell.
- **Change.** `sec_edgar.py`: `HEADLINE_MAX_CHARS` is 1200 (was 400). New `_boundary_before(text, limit, start=0)` finds the last line end or sentence end. `extract_outlook` and `_shorten` cut there and append `" [shortened by TradingAgents]"` when text was dropped by the length cap or from inside a paragraph. `OUTLOOK_MAX_CHARS` is unchanged at 3000.
- **Also.** When a release has no "Exhibit 99.1" label (about half do not), the headline is now taken from the top of the release. Before, it was empty.

### 0.4 An unreadable rating was recorded as Hold

- **Change.** `tradingagents/agents/utils/rating.py`: new `UNKNOWN_RATING = "Unknown"`, and `parse_rating(text, default=UNKNOWN_RATING)`. `web/report_writer.py`: new `status_line(decision)`; for "Unknown" the report header reads "Complete — no rating could be read from the final decision; see the Portfolio Manager section".
- **Now.** `process_signal` and the memory log can return or store "Unknown". No other code was found that assumes the rating is one of the five levels.

### 0.5 Every analyst issued its own buy/hold/sell call

- **Change.** In the four files under `tradingagents/agents/analysts/`, the instruction to prefix "FINAL TRANSACTION PROPOSAL: BUY/HOLD/SELL" is replaced by: "Do not give a buy, hold or sell recommendation; the rating is decided later, after the debate, by the Portfolio Manager." The Trader still ends with the proposal line.

### 0.6 Hold was the instructed fallback for poor data

- **Change.** `tradingagents/agents/managers/research_manager.py` and `portfolio_manager.py`: the Hold definitions no longer mention data quality, and both prompts now say: "Missing, poor or disputed data is not a reason to choose Hold: leave out what cannot be verified, say so, lower confidence and position size, and still give the rating the remaining evidence supports." This agrees with the approved standing rule `CONSOLIDATED-C03`. `agents/schemas.py` needed no change.

### 0.7 Debate turns ran together

- **Problem.** Each turn was stored as `"\n" + "Bear Analyst: " + text`, so a turn beginning with a heading printed the heading marks as plain text.
- **Change.** `tradingagents/agents/utils/agent_utils.py`: new `append_turn(history, speaker, content)`. The five debater files (`researchers/bull_researcher.py`, `bear_researcher.py`, `risk_mgmt/aggressive_debator.py`, `conservative_debator.py`, `neutral_debator.py`) use it for the shared history and the speaker's own history.
- **Now.** A turn is stored as `### Bear Analyst`, a blank line, then the text, with a blank line between turns. The fields the graph routes on (`current_response`, `latest_speaker`) are unchanged and still start with the speaker's name.

### 0.8 Reports cited rule numbers

- **Change.** `tradingagents/policy_store.py` `load_approved_policies`: rules are listed as bullets (`- [SEVERITY] rule text *(scope: …)*`), not numbered, and the block opens with "Apply these rules in your work but do not cite, number or quote them: say what you did and why in plain words."

### 0.9 Web server: requests from other sites, and unchecked policy ids

- **Problem.** The local web server has no login. A page open in the same browser could send a request that approves a rule (rules go into every prompt) or stops a run. Also, the policy id from the address was used as a file name unchecked; the failing test showed a crafted id reached a file in the approved-rules folder.
- **Change.** `web/evaluator.py`: `_valid_policy_id` (pattern `[A-Z0-9-]{1,64}`, full match) guards `approve_candidate` and `reject_candidate`; a bad id returns `False`, which the server turns into 404. All existing ids fit the pattern.
- **Change.** `web/server.py`: new ASGI middleware `RefuseCrossSiteWrites`. A POST, PUT, PATCH or DELETE that carries an `Origin` header is answered 403 unless the origin's host and port equal the request's `Host` header, or the origin is `http://localhost:5173` while `TRADINGAGENTS_WEB_DEV=1` (the Vite development server). Requests with no `Origin` header (curl, scripts) pass. GET requests are not checked.
- **Not covered.** DNS rebinding, where a hostile page makes its own name resolve to the local machine. A fixed list of allowed `Host` values would close it.

### 0.10 Prices were not described as adjusted

- **Change.** `fact_sheet.py` `_price_section` adds: "All prices here and in the price tools are adjusted for splits and dividends, so an older close can differ slightly from the price quoted on that day".

### 0.11 Outcomes were never recorded

- **Change.** `web/evaluator.py`: new `record_due_outcomes(today=None, close_fn=_close_on_or_before) -> int`. For every case, for each review date that has passed and has no outcome yet, it stores the outcome and never recomputes one already stored. A case that cannot be priced is skipped and tried again next time. `evaluate_run` calls it at the end, inside a try/except, so a failure cannot break a run. Helpers: `_benchmark_for(ticker)` (uses the benchmark settings in `DEFAULT_CONFIG`, `SPY` by default) and `_close_on_or_before(symbol, day)` (uses `load_ohlcv` from `tradingagents/dataflows/stockstats_utils.py`).
- **Outcome format**, keyed by review date inside the case file's `outcomes`:

```json
"2026-11-07": {
  "decision_close": 28.46,
  "review_close": 45.79,
  "return_pct": 60.89,
  "benchmark": "SPY",
  "benchmark_return_pct": -4.99,
  "excess_return_pct": 65.88,
  "recorded_at": "2026-12-15T02:05:06.813773Z"
}
```

  Closes are the last adjusted close on or before each date. `excess_return_pct` is the share's return minus the benchmark's.
- **Backfill done on the real data.** 19 outcomes were written across 18 cases; no review date that has passed is left without an outcome. Three cases are not yet due. One result was checked by hand against raw closes and matched. Of 8 outcomes for runs recorded as BUY, 4 beat the benchmark at 30 days and 4 did not; that is too few to conclude anything. A copy of the 21 case files as they were before the backfill is in a temporary folder on the owner's machine (path given to the owner in chat).
- **Limits.** It runs only after a web run that produced a critic review, so command-line runs never trigger it. It records price change only; it does not yet say whether the call was right (that needs the decision in structured form, Phase 4.1). The case's `original_action` comes from the critic's output and is blank in 4 of the 21 cases.

### 0.12 The documented test command reported nothing

- **Change.** `.claude/CLAUDE.md` now gives `rtk python -m pytest tests/ -x -q` and the `-k` variant. This file is in `.gitignore`, so the change is local.

### 0.13 A stale earnings release could be quoted as the latest (added after the third report)

- **Problem.** `latest_earnings_release` took the newest 8-K whose EDGAR index entry lists Item 2.02 (results of operations). The index entry for one company's third-quarter release listed only Item 9.01 (exhibits), although the filing itself says Item 2.02. The tool skipped it and used the second-quarter release. Under the old code that showed as "no outlook section". Under the 0.2 fix it would have been worse: the older release's outlook, guidance for a quarter already reported, would have been quoted as current.
- **Change.** `tradingagents/dataflows/sec_edgar.py`:
  - `latest_earnings_release` now walks the company's 8-Ks from newest to oldest. An 8-K indexed with Item 2.02 is accepted as before. An 8-K indexed with Item 9.01 but not 2.02 is opened, and accepted only if its own text names Item 2.02. At most 8 such filings are opened per run (`_UNTAGGED_8K_CHECKS`).
  - New helpers: `_document_list(base, accession)` (every HTML document in a filing with its declared type), `_filing_folder(cik, accession)`, `_reports_results(cik, accession)`. `_exhibit_from_document_list` now uses `_document_list`.
  - If the chosen release was filed on or before the end of the latest quarter reported in a 10-Q or 10-K, it is about an earlier quarter. The function then returns it with a new key `"predates_period"` (that quarter's end date) and no headline or outlook, and does not fetch the press release.
- **Change.** `fact_sheet.py` `_guidance_section` has a third gap message for that case: "the newest earnings release found (filed …) is older than the latest reported quarter (period ended …), so the release for that quarter was not found and no guidance is quoted…". No release section is printed.
- **Checked.** Against that company's real index entries and document layout (read on sec.gov), with network calls replaced by stand-ins, the function now picks the third-quarter release.
- **Still missed.** A results release furnished under another item only, with no "Item 2.02" in the 8-K's text. A mis-indexed release older than 8 other exhibit-bearing 8-Ks.

### 0.14 Lease obligations were reported as debt (added after the third report)

- **Problem.** The vendor's balance-sheet row "Total Debt" includes lease obligations. For a company with no borrowings and large leased warehouses, the fact sheet printed "net debt $58.1M" when the company held $417.3M of cash and short-term investments and owed no borrowings. The Research Manager, the Portfolio Manager and the critic all treated an "opaque debt structure" as a risk. Enterprise value was overstated for use with cash-flow figures that are already after lease payments.
- **Change.** `tradingagents/dataflows/fact_sheet.py` `_balance_section` reads the vendor row "Capital Lease Obligations". When it is present and not zero:
  - borrowings = "Total Debt" minus lease obligations (never below zero);
  - the headline is net cash or net debt **before lease obligations**, followed by the lease amount and the figure including leases;
  - enterprise value is stated before lease obligations, with the lease-inclusive figure in brackets, and a sentence saying operating and free cash flow are after operating-lease payments.
  - New helper `_net(v)` renders "net cash $X" or "net debt $X".
- **Change.** `tradingagents/agents/critics/report_critic.py`: the critic's net-cash recheck line now says to use borrowings on the fact sheet's basis and not to subtract lease obligations.
- **Now.** When the vendor reports no lease row (or zero), the balance line is word for word what it was. Checked on the vendor's live figures for the company in the third report: net cash $417.3M before leases, net debt $58.1M including them; enterprise value $2,002.2M before, $2,477.6M including.
- **Limit.** The vendor gives operating and finance leases as one figure. Finance leases are closer to borrowings; they are not separated.

## 6. Behaviour other code and prompts must now expect

| What | Before | Now |
|---|---|---|
| `parse_rating` / `process_signal` when no rating is found | `"Hold"` | `"Unknown"` |
| Debate history strings (`history`, `bull_history`, and so on) | `Bull Analyst: text` lines joined by one newline | `### Bull Analyst`, blank line, text; turns separated by a blank line |
| Standing-rules block in prompts | Numbered list | Bullets, with an instruction not to cite rules |
| `latest_earnings_release` result | Keys `filed`, `url`, `headline`, `outlook` | Also `exhibit` (file name or `None`) |
| Guidance gap text in the fact sheet | One message | Two messages (release not located; release read, no heading) |
| Release headline in the fact sheet | Up to 400 characters, could be empty | Up to 1200 characters, cut at a sentence or line end |
| Analyst reports | Began with a FINAL TRANSACTION PROPOSAL line | No buy/hold/sell call |
| Cross-site POST to the web server | Accepted | 403 |
| Approve or reject with an id outside `[A-Z0-9-]{1,64}` | Used as a file name | Refused (404) |
| Case files | `outcomes` always empty | Filled for review dates that have passed |
| Which 8-K `latest_earnings_release` picks | Newest one indexed with Item 2.02 | Newest one that reports results: indexed with Item 2.02, or indexed with Item 9.01 and naming Item 2.02 in its text |
| `latest_earnings_release` when the release found is older than the latest reported quarter | Returned and quoted as the latest | Returned with `predates_period` set and no text; the fact sheet prints a gap and no release section |
| Fact-sheet net cash, and the `net_cash` and `ev` values `_balance_section` returns, when the vendor reports lease obligations | Cash + short-term investments − "Total Debt" (leases counted as debt) | Before lease obligations; the lease-inclusive figures are printed beside them |
| Fact-sheet "enterprise value" and "EV / TTM revenue" for such a company | Included lease obligations | Exclude them (lower than before by the lease amount) |

Caution about old data: before this change an unreadable rating was stored as "Hold". Older "Hold" entries in the memory log and in saved cases may include some of these, and they cannot be told apart.

## 7. Decisions taken during Phase 0

Each was a judgement call the plan did not settle. The cost if it was the wrong call is given.

1. The press release is located from the filing's document list first, the name guess second. Cost: one extra SEC request when the list is unavailable.
2. Heading rules cover only the three layouts seen in real filings. Cost: "targets" wording and prose-only outlooks are still missed.
3. Test releases are made-up text modelled on real layouts, not copies of filings. Cost: a change in real layouts would not be caught by the tests.
4. Headline cap raised to 1200 characters; the "shortened" note appears only when text was dropped. Cost: a slightly longer fact sheet.
5. Headline taken from the top of the release when there is no "Exhibit 99.1" label (not in the plan). Cost: the headline may include lines from the title block.
6. Analysts are told not to give a buy/hold/sell call (the plan said only to remove the old instruction). Cost: one more prompt sentence.
7. The speaker's name is kept at the start of `current_response` because graph routing reads it. Cost: none found.
8. Rules are un-numbered as well as carrying the "do not cite" instruction (the plan said header only). Cost: rules can no longer be referred to by position; their ids remain in the YAML files.
9. The origin check applies to every state-changing request, not only approve, reject and stop. Cost: a non-browser tool that sends a foreign `Origin` header gets 403.
10. Requests without an `Origin` header pass. Cost: DNS rebinding is not covered.
11. An outcome is price change, benchmark change and the difference, with no verdict on the call. Cost: field names may need migrating in Phase 4.
12. Outcome recording is called from the web run path, not from the graph. Cost: command-line runs do not record outcomes.
13. `_benchmark_for` repeats eight lines of logic from `TradingAgentsGraph._resolve_benchmark` rather than changing the graph class. Cost: the two copies can drift.
14. No commits were made per item and no independent reviewer was used. Cost: the author's blind spots are unchecked.
15. Net cash and enterprise value are headlined before lease obligations (0.14). Reason: the revenue and cash-flow figures they are paired with are after operating-lease payments. Cost: for a company with large finance leases, enterprise value is understated; the lease-inclusive figure is printed beside it. This changes the printed enterprise value for every company that has leases.
16. The vendor's single lease figure is used; operating and finance leases are not separated from SEC data (0.14). Cost: as in 15.
17. An 8-K that the index does not mark as an earnings release is accepted only if its own text names Item 2.02, and at most 8 are opened per run (0.13). Cost: up to 16 extra SEC requests in the worst case, none in the usual case.
18. A release older than the latest reported quarter is not quoted at all (0.13). Cost: full-year guidance from an older release that still stands is withheld, and reported as a gap.

## 8. Outstanding from Phase 0

Not started, in rough order of value:

1. **Commit the work.** The owner has not yet said to commit.
2. **Restart the web server, then run one full analysis** and check the output: no analyst section gives a buy/hold/sell line; no "per rule N" citations; debate turns appear under headings; guidance is found for a company whose release file has an unusual name; the balance-sheet date is the latest filed quarter for a company on a 52/53-week year; a company that leases its premises shows borrowings and lease obligations separately; the release quoted is for the latest reported quarter. Re-running the third report's ticker covers the last two.
3. **Type check.** Install `mypy` (owner's decision) and run `rtk mypy tradingagents/ --ignore-missing-imports`.
4. **Independent review** of the diff, especially `sec_edgar.py`, `web/server.py` and `web/evaluator.py`.
5. **0.15 Billings table only where it means something** (plan 3.1 item 11). Not started. The table is printed for any company with deferred revenue, however small, and "billings" then appears in monitoring triggers for companies where it equals revenue.
6. **0.16 Second industry label** (plan 3.1 item 10). Not started. Show the SEC industry code beside the vendor's sector and industry and flag a disagreement; decide whether rules scoped to an industry should apply when the two disagree. Rule scope tags come from the vendor label alone today (`policy_store.py`, `policy_tags_for_identity`).

Small items left on purpose:

- Outlook wording "targets" and prose-only outlooks are not detected (0.2).
- DNS rebinding is not covered (0.9).
- Outcome closes are stored with floating-point noise (for example 28.459999…).
- Outcome recording runs before the PDF is saved, so a slow price download delays the report by a few seconds.
- `recorded_at` uses `datetime.utcnow()`, which is deprecated from Python 3.12; it matches the existing `created_at` style.
- `tradingagents/policy_store.py` and `web/report_writer.py` have Unix line endings in the working copy (they did before); git prints a warning only.

## 9. Outstanding: Phases 1 to 6

None of this has been started. Each phase is meant to get its own implementation plan under `docs/superpowers/plans/` before work begins. Item numbers match the plan.

### Phase 1 — Structured facts and one valuation method

Goal: every run, for every stock, gets the same valuation method, computed in code.

- **1.1** `build_fact_sheet` returns a dictionary of figures as well as the text, and the dictionary goes into the run state. Add gross and operating margin by quarter, consensus estimates labelled with their fiscal period end dates, and current multiples (trailing price-to-earnings, price to each consensus year, enterprise value to revenue, free-cash-flow yield).
- **1.2** New module `tradingagents/dataflows/valuation.py` producing a "valuation frame": twelve-month-forward earnings and the multiple on it; one fixed definition of the base case, printed in plain words; the company's own multiple over five years (low, median, high, where today sits); and a function that turns scenario inputs into prices, a weighted value, upside, downside and reward-to-risk, rejecting probabilities that do not sum to 100%.
- **1.3** A numeric buy test in configuration, replacing the standing rule `ARITHMETIC-INCONSISTENCY-E2934768` ("meaningfully above entry"). Retire that rule once this exists.
- **1.4** One time horizon per run, set in configuration (`decision_horizon_months`), given to every agent and used when scoring outcomes.
- **1.5** Make the fundamentals tool ignore data later than the run date in backdated runs, as the fact sheet already does (`y_finance.py:333-336`).
- **Done when:** two runs of one ticker on one day print identical frames; two tickers can be compared on one line; a stock that split inside the five-year window gives a continuous multiple history.
- Optional later: the same multiples for a small peer group.

### Phase 2 — Each agent stays in its lane

A lane is the subject one analyst is responsible for.

- **2.1** Give the Market and News analysts the kind of restriction the Fundamentals analyst has. Technicals: price, trend, momentum, volatility, levels. News: events and the economy. Neither values the company or builds scenarios, and neither reports on data outside its lane.
- **2.2** `get_instrument_context_from_state` takes a role, and each role gets only the fact-sheet sections it needs. Rules gain an optional `roles` field and are filtered by it.
- **2.3** Scenarios are built in one place: the Fundamentals analyst proposes inputs; later agents may change an input and must say which and why; code does the arithmetic.
- **2.4** Debaters argue and do not issue a transaction proposal. Each turn receives the opponent's last turn and a short list of points already made, not the full history twice. A seat is not asked to answer a seat that has not yet spoken (in the third report the Conservative seat opened by answering an empty Neutral turn).
- **2.5** Give the Research Manager and the Trader the inputs their prompts say they have (analysts' summary tables and the fact dictionary).
- **2.6** Word limits per role; replace "very detailed" wording with "concise; lead with the conclusion".
- **Done when:** no analyst section holds a transaction proposal, a scenario table (other than Fundamentals) or another lane's analysis; reports are about a third of today's length; prompt tests cover each role's inputs.

### Phase 3 — Structured decision, checks in code, one record per run

- **3.1** `PortfolioDecision` and `ResearchPlan` carry scenarios as typed rows, plus: action for a new buyer, action for an existing holder, position size, entry trigger, technical and fundamental invalidation, horizon, confidence. The five-level rating stays and is defined from the two actions.
- **3.2** The "Verified Facts" table and the scenario table are printed by code from the fact dictionary, not typed by the model.
- **3.3** Validators in a new `tradingagents/validation.py`, run after the Portfolio Manager: probabilities sum to 100%; scenario inputs exist in the fact dictionary; the stop is on the correct side; horizon matches the run; and a "what changed" line comparing the Research Manager's and Portfolio Manager's scenario values.
- **3.4** A run bundle: one function, used by the library, command-line and web paths, that writes one file per run with the fact dictionary, valuation frame, ids of the rules injected, model settings, every section, the structured decision, validator results, and time and tokens per step. Today web runs leave no machine-readable record. The bundle and the report header should also carry the code version (commit, whether there were uncommitted changes, when the server process started): the third report looked like a test of the new code and was not, and nothing in it said so.
- **Done when:** a scenario arithmetic error or a changed headline value cannot reach the report without a validator line; every run from every entry point leaves a bundle.

### Phase 4 — Grade on outcomes; rework the critic

- **4.1** Extend the outcome job started in 0.11: add largest fall, and whether the invalidation price or the target was reached. Store the Portfolio Manager's structured decision in the case, not the critic's reading of it. Replace the existing five-day scoring (`graph/trading_graph.py:335-340`) with this job, for all tickers and all entry points. Fold `_benchmark_for` and `_resolve_benchmark` into one.
- **4.2** A scoreboard in the web interface: results by rating, by confidence, by critic verdict, and whether outcomes fell inside the bear-to-bull range.
- **4.3** Critic output as a typed schema with no sample values in the prompt. Today the critic copies its own example: confidence is 2 in every logged run that parsed.
- **4.4** Narrow the critic to reasoning (causes claimed without a source, evidence left out, unexplained changes between steps), and have it flag unsupported caution as well as unsupported optimism. Mechanical checks move to the validators.
- **4.5** Each run stores the ids of the rules it used, so rules can be compared with outcomes and retired on evidence.
- **Done when:** all critic outputs parse; verdict and confidence vary between runs; every due case has an outcome; the scoreboard shows results by rating.

### Phase 5 — Report layout and shared economic data

- **5.1** Decision first: page one is a summary printed by code. The Portfolio Manager's reasoning follows; analyst reports and debates become appendices.
- **5.2** Debates printed turn by turn, in the order spoken (today: all bull turns, then all bear turns).
- **5.3** One snapshot of economic series, built in code once per date and cached, so two runs on one date quote the same figures.
- **5.4** Optional: a list of the largest daily price moves with dates, volume and same-day headlines.
- **Done when:** the decision and its numbers are on the first page; two runs on one date quote the same economic figures.

### Phase 6 — Speed

- **6.1** Use the per-step timings from the run bundle to find the slow steps first.
- **6.2** Run the four analysts side by side. This changes the graph wiring and needs an adversarial review.

### Review findings and where each is handled

| Finding (plan section) | Status |
|---|---|
| Stale balance sheet (3.1.1), guidance lookup (3.1.2), cut release text (3.1.3), adjusted prices (3.1.6) | Fixed in Phase 0 |
| Margins missing (3.1.4), consensus periods unlabelled (3.1.5) | Phase 1.1 |
| Backdated runs see today's vendor figures (3.1.7) | Phase 1.5 |
| No fixed valuation method, multiples with no anchor (3.2.1, 3.2.2) | Phase 1.2 |
| Buy test compares a 12-month figure with a one-day figure (3.2.3) | Phase 1.3 |
| No run-level horizon (3.2.4) | Phase 1.4 |
| Rating words do not fit what the system knows (3.2.5) | Phase 3.1 |
| Analyst proposal lines (3.3.2), Hold as fallback (3.3.4), rule-number citations (3.3.8) | Fixed in Phase 0 |
| Analysts outside their lane (3.3.1, 3.3.3) | Phase 2.1 |
| Research Manager and Trader lack the inputs their prompts name (3.3.5, 3.3.6) | Phase 2.5 |
| Debaters receive the debate twice (3.3.7) | Phase 2.4 |
| Length is requested (3.3.9) | Phase 2.6 |
| Scenario table is free text (3.4.1) | Phase 3.1, 3.2 |
| Unreadable rating became Hold (3.4.2) | Fixed in Phase 0 |
| Web runs leave no record; three entry points repeat post-run steps (3.4.3, 3.4.4) | Phase 3.4 |
| Outcomes never recorded (3.5.1) | Started in Phase 0; completed in Phase 4.1 |
| Stored action comes from the critic (3.5.2); five-day scoring (3.5.6) | Phase 4.1 |
| Critic copies its example (3.5.3); critic misreads (3.5.4); rule loop leans cautious (3.5.5) | Phase 4.3, 4.4 |
| No record of which rules were active (3.5.7) | Phase 3.4, 4.5 |
| Decision at the end (3.6.1); debates one speaker at a time (3.6.2) | Phase 5.1, 5.2 |
| Turns ran together (3.6.3) | Fixed in Phase 0 |
| Economic data fetched ad hoc (3.7.1) | Phase 5.3 |
| Analysts run one after another (3.8.1); no per-step timing (3.8.2) | Phase 6.2; Phase 3.4 |
| Cross-site requests and unchecked policy id (3.9.1, 3.9.2) | Fixed in Phase 0 |
| Stale earnings release taken as the latest (3.1.8); lease obligations reported as debt (3.1.9) | Fixed (0.13, 0.14) |
| Industry label from one vendor (3.1.10) | 0.16, not started |
| Billings table printed for every company with deferred revenue (3.1.11) | 0.15, not started |
| A risk seat answers seats that have not spoken (3.3.10) | Phase 2.4 |
| A report does not say which code produced it (3.4.5) | Phase 3.4 |

The third report (GCT) also repeated these earlier findings on a company in another industry: 3.2.1 (six valuation headlines from −5.7% to +13.9%), 3.2.3 (12-month upside judged against one day's range), 3.2.4 (12 months in one section, 3–6 months in the decision), 3.3.1, 3.1.4 (margins worked out on a vendor revenue line that differs from the SEC figure), 3.4.1 (a scenario row with an earnings figure from no source and a mislabelled multiple, passed by the critic) and 3.6.1 (5,050 lines; the decision starts at line 4,733).

## 10. Decisions the owner still has to make

1. **Buy test** (1.3): which measure and threshold. Suggested start: expected return over the horizon of at least 15% and reward-to-risk of at least 2 to 1.
2. **Horizon** (1.4): 12 months is the natural default for valuing on consensus earnings.
3. **Headline wording** (3.1): keep the five-level rating as the headline, or lead with two actions (new buyer, existing holder). Suggested: the two actions.
4. **Owner's position as an input**: a "I hold this / I do not" field on the web form. Not in the plan.
5. **Peer multiples** (Phase 1, optional): more context for a few extra data calls per run.
6. **Analysts in parallel** (6.2): a few minutes saved for a change to the graph.

## 11. What to avoid

- More standing rules for things code can compute (arithmetic, how to build a scenario). Phases 1 and 3 make those rules unnecessary.
- Rules or prompt wording that mention a ticker, sector, price or date.
- Removing a layer of the decision flow.
- Trusting `rtk pytest` as proof of anything: it reports no tests in this repo.

## 12. Files changed in Phase 0

Modified (27):

- `tradingagents/dataflows/fact_sheet.py`, `tradingagents/dataflows/sec_edgar.py`
- `tradingagents/agents/critics/report_critic.py` (one line, 0.14)
- `tradingagents/agents/utils/rating.py`, `tradingagents/agents/utils/agent_utils.py`
- `tradingagents/agents/analysts/market_analyst.py`, `news_analyst.py`, `fundamentals_analyst.py`, `sentiment_analyst.py`
- `tradingagents/agents/managers/research_manager.py`, `portfolio_manager.py`
- `tradingagents/agents/researchers/bull_researcher.py`, `bear_researcher.py`
- `tradingagents/agents/risk_mgmt/aggressive_debator.py`, `conservative_debator.py`, `neutral_debator.py`
- `tradingagents/graph/signal_processing.py` (docstring only)
- `tradingagents/policy_store.py`
- `web/evaluator.py`, `web/report_writer.py`, `web/server.py`
- `tests/test_fact_sheet.py` (+10 tests), `tests/test_sec_edgar.py` (+21), `tests/test_debate_prompts.py` (+3 functions, 7 cases), `tests/test_policy_store.py` (+1, 1 changed), `tests/test_signal_processing.py` (2 changed), `tests/test_memory_log.py` (1 changed)

New (6):

- `tests/test_web_report_writer.py`, `tests/test_decision_prompts.py`, `tests/test_web_security.py`, `tests/test_case_outcomes.py` (36 test cases between them)
- `docs/superpowers/specs/2026-12-14-analysis-quality-review.md` (the plan)
- `docs/superpowers/specs/2026-12-14-phase0-handoff.md` (this brief)

Outside version control: `.claude/CLAUDE.md` (test command), and 18 case files in `policy_memory/cases/` (outcomes added).

## 13. How to check the state yourself

```bash
git status --short                      # expect the files in section 12
rtk python -m pytest tests/ -x -q       # expect 931 passed, 2 skipped
```
