# PLAN.md: build plan

Deadline: about 2 days. Priorities: **MUST** (needed for the application), **SHOULD** (makes it stand out), **COULD** (only if time is left).
Work top to bottom. Each task has acceptance criteria. Don't start a task until the one before it meets them.

---

## Phase 0: Lock in Day 1 on the full universe  (MUST, ~1h)

- [x] **0.1 Full real run.** `python -m fimon.cli all`. If iShares blocks the download, save both CSVs manually and use `fetch --lqd --govt`.
  - Accept: `reports/<date>/validation_summary.json` covers about 3,400 bonds, and `n_unpriced` is 0 or each unpriced bond is listed with a reason.
- [x] **0.2 Review unexplained mismatches.** Open `validation_detail.csv` and filter `explanation == "unexplained"`. Look for patterns (sector, maturity, new issues, coupon rounding). Add a classifier rule only if a specific structure reproduces iShares' number, and add a test for it.
- [x] **0.3 Portfolio-level check.** Add to `validate.py`: our LQD-only duration and average spread vs LQD's published fund-level effective duration and OAS (from the fund page or the `get-fund-document` API). Report the gap and explain it (G-spread vs OAS; the bullet model).
- [x] **0.4 Update README** with full-universe numbers (replace the sample block, but keep the sample/full labels). `git init` and make the first commit. Check that `data/` and `reports/` aren't tracked.
- [x] **0.5 Second snapshot.** Either run `fetch` again after the next business day's holdings post, or try the historical `get-fund-document?...asOfDate=` endpoint in CLAUDE.md to backfill the previous business day. Phase 1 needs two dates.

---

## Phase 1: What changed, and why  (MUST, ~3h)

- [x] **1.1 P&L attribution** in `fimon/engine/attribution.py`: `attribute(day0, day1) -> DataFrame` per bond, for CUSIPs held both days, with position sizes fixed from day 0.
  - `roll`: reprice at the day-1 date with the day-0 curve and day-0 z-spread, minus the day-0 dirty value. Add coupons paid between the dates.
  - `curve`: reprice with the day-1 curve and day-0 z-spread, minus the roll-adjusted value.
  - `spread`: actual day-1 value (from the day-1 iShares price) minus the curve-adjusted value.
  - `residual`: actual change minus (roll + curve + spread). This should be about 0 by construction; it's the reconciliation check.
  - Report holdings added and removed separately.
  - Accept: tests show the components sum to the actual change within $1 per bond, and that a pure curve shift with unchanged spreads gives spread ≈ 0.
- [x] **1.2 Movers** in `fimon/engine/movers.py`: `top_spread_movers(n, by="issuer"|"sector")` (z-spread change in bp, MV-weighted) and `curve_change()` (bp change per tenor, 2s10s and 5s30s slope change).
- [x] **1.3 Relative value (SHOULD).** Within each sector, fit spread against duration (a robust linear or LOWESS fit), and flag bonds whose residual is beyond ±2 robust standard deviations as cheap or rich. Accept: a table with bond, sector, spread, fitted value and residual in bp.
- [x] **1.4 CLI.** Add `python -m fimon.cli changes --from D0 --to D1`, writing `reports/<D1>/changes.json`.

---

## Phase 2: Credit fundamentals  (SHOULD, ~2h)

- [x] **2.1 Issuer to ticker mapping.** LQD names (e.g. "META PLATFORMS INC", "BANK OF AMERICA CORP MTN") to SEC CIKs via `company_tickers.json`, using fuzzy title matching plus a hand-checked override map in `fimon/credit/issuer_map.csv` for the top 40 issuers by weight. Unmapped issuers are reported, not guessed.
- [x] **2.2 Fundamentals** in `fimon/credit/fundamentals.py`: from 10-K FY values (and the latest 10-Q where useful), compute total debt, EBITDA (operating income + D&A), debt/EBITDA, interest coverage (EBIT / interest expense), net debt, and the change vs the prior year. Use the `XBRL_TAGS` fallbacks. *(Done with 10-K values only; 10-Q not used yet, noted in README limitations.)* Each metric carries `{value, tag_used, fiscal_period, filed, accession}` for provenance, or `"not available"`.
- [x] **2.3 Flags.** Watchlist if debt/EBITDA > 4x, coverage < 3x, or leverage up more than 1x year over year. Banks are excluded from leverage ratios (they need different metrics); say so in the output.
- [x] Accept: works for the top 20 non-bank issuers, provenance is present on every number, and there's a test on a cached companyfacts JSON.

---

## Phase 3: Tools + agents  (MUST, ~3h)

- [x] **3.1 Tool layer** in `fimon/agents/tools.py`: pure functions returning JSON-serialisable dicts. Each call is appended to an **evidence ledger** (`run_id`, `tool`, `args`, `output`, `timestamp`).
  - Core: `get_portfolio_summary`, `get_pnl_attribution`, `top_spread_movers`, `run_scenario(rate_shifts_bp, spread_shift_pct)`, `get_hedge`
  - Next: `get_relative_value(sector)`, `get_issuer_fundamentals(ticker)`, `search_filing(ticker, query)` (small RAG over one 10-Q, COULD)
  - *Done: all except `search_filing` (COULD, first in the cut order). Added `get_curve_change` and `get_credit_watchlist` for the monitor's priorities.*
- [x] **3.2 LangGraph graph** in `fimon/agents/graph.py`: monitor, then writer, then verifier. If the verifier finds issues, it loops back to the writer with the list of failed claims (max 2 revisions), then publishes.
  - **Monitor:** tool-calling agent that picks what matters today (biggest P&L drivers, spread movers, curve moves, watchlist issuers).
  - **Writer:** drafts the brief (~1 page). It may only state numbers present in the ledger, and it cites a ledger entry id per number, e.g. `[E12]`.
  - Model set via `.env` (`LLM_MODEL`). Temperature 0.
- [x] **3.3 Guards:** `recursion_limit=25`, a maximum of 12 tool calls per run, a stop if the same tool is called with the same args twice, a per-run cost cap (e.g. $0.25), and timeouts on tools and LLM calls.
- [x] Accept: `python -m fimon.cli brief --date D1` produces `reports/<D1>/brief.md` with ledger citations, and works end to end on real snapshots.
  - Claude Opus 4.6 on Bedrock published the December 11 brief with all citations resolved against the ledger. Run `ad1bc40e6abe` cost $0.1881. Monitor turns 2 and 3 and the writer revision reported cache reads.

---

## Phase 4: Verifier  (MUST, ~2h; the centrepiece)

- [x] **4.1 Claim extraction** in `fimon/verify/claims.py`: rule-based (numbers with units: $, mm, bp, %, years, x) plus an LLM extraction into structured claims `{text, value, unit, entity, direction, cited_evidence}`.
- [x] **4.2 Checks** in `fimon/verify/verifier.py`:
  - numeric: the value matches the cited ledger value (tolerance: 1% relative, 0.5bp for bp, 0.01y for duration, with rounding awareness)
  - direction: "widened / tightened / rose / fell" matches the sign
  - entity: issuer, sector or tenor matches the ledger record
  - support: qualitative causal claims ("due to ...") need cited evidence. An LLM judge checks entailment; with no evidence, the claim is flagged as unsupported.
  - Output per claim: `verified | mismatch | unsupported`, with a reason. The brief is blocked from publishing if any claim fails after revisions; failures are logged.
- [x] Accept: unit tests with hand-made claims for each failure type. The scripted graph also exercises revision and blocking, including an unsupported causal claim and a draft preserved when the budget stops verification.

---

## Phase 5: Evaluation  (MUST, ~2h; this becomes the resume metrics)

- [x] **5.1 Error injection** in `evals/inject.py`: take clean verified briefs and inject about 100 errors (wrong number ±10–50%, flipped direction, swapped issuer or sector, wrong tenor, fabricated cause). Measure **catch rate by error type** and the **false-alarm rate on clean briefs**. Save to `evals/results/verifier.json`.
- [x] **5.2 Tool-use gold set** in `evals/tool_gold.jsonl`: about 20–25 PM questions ("What if the 10y rises 50bp and BBB spreads widen 30%?") with the expected tool and args. Score tool selection accuracy, argument accuracy, and answer numeric accuracy against the engine.
- [x] **5.3 Judge calibration (SHOULD):** hand-label about 50 qualitative claims and report how often the LLM judge agrees with you.
- [x] **5.4 Writer's raw error rate** before verification vs after (from the run logs).
- [x] Accept: `python -m evals.run_all` prints a results table, and the README Evaluation section is updated.
  - Done 2026-12-14. Results are saved as `verifier_v1_seed7.json` (dev), `verifier_v2_seed11.json` (held-out seed) and `verifier_clean_v3.json`, not one `verifier.json`, plus `tool_use.json`, `judge.json` and `writer.json`. Judge labels come from Claude and Codex labelling separately, not a human. The writer adjudication is Claude's.

---

## Phase 6: Monitoring + outputs  (SHOULD, ~1.5h)

- [ ] **6.1 LangSmith tracing** via env vars (free Developer tier, 5k traces/month).
  - Code done 2026-12-14: tracing turns on when `LANGSMITH_API_KEY` is set, each brief's trace carries run name, tags and metadata (run id, dates, models), and `brief_run.json` records whether tracing was on. **Not yet live:** the key in `.env` is empty, so no traces have been sent.
- [x] **6.2 Run log** in `fimon/monitoring/runlog.py`: a SQLite table `runs(run_id, date, model, tokens_in, tokens_out, cost_usd, latency_s, n_tool_calls, n_failures, claims_total, claims_verified, claims_blocked, data_as_of)`.
- [x] **6.3 Run-health footer** on every brief: `Run health: 7 tool calls · $0.04 · 52s · 0 failures · verifier 23/24 · data as of 12/11 close`.
- [x] **6.4 One-slide summary** in `fimon/report/slide.py` (python-pptx): DV01/CS01, scenario table, hedge, top movers, watchlist, and 3 verified takeaways.
- [x] **6.5 Data-freshness guard:** if the curve date and holdings date differ, or the snapshot is stale, say so in the brief rather than silently using old data.
  - Done 2026-12-14. 6.2 also records status, revisions and data warnings, and `python -m fimon.cli runlog` imports older runs. 6.4 is `python -m fimon.cli slide` (also run after a published brief). Its takeaways are the published brief's summary bullets whose claims all verified.

---

## Phase 7: Ship  (MUST, ~1h)

- [x] **README:** Evaluation first (engine validation, verifier catch rate and false alarms, tool-use accuracy, run health), then architecture diagram, data sources, limitations (model card), quick start. *(Done 2026-12-14; detail moved to `docs/engine.md` and `docs/agents.md`.)*
- [ ] **2-minute demo** (screen recording): run `all`, open the brief, show a blocked claim, show the eval table.
- [x] **Push to GitHub** (public). Check one more time that no data files are tracked. *(Done 2026-12-15: github.com/Somya2907/fi-credit-monitor. Before the push, history was rewritten once: the iShares test fixture replaced with synthetic values in every commit, author email set to the GitHub no-reply address.)*
- [x] **Resume bullets** with real numbers *(drafted in chat 2026-12-14, not stored in the repo)*, e.g.
  - "Built a QuantLib risk engine on live Treasury curves and ~3,400 real LQD/GOVT holdings; matched iShares-published YTM/duration on X% of bonds (MAE Ybp), with key-rate DV01, CS01, full-revaluation scenarios and bucket hedging"
  - "Built LangGraph agents that write daily portfolio briefs from tool outputs only; a claim verifier caught Z% of injected errors at W% false alarms, with LangSmith tracing of cost, latency and failures"

---

## Cut order if time runs short
Cut these first, in order: `search_filing` RAG, then judge calibration (5.3), then relative value (1.3), then the slide (6.4), then Phase 2 (credit).
**Never cut:** Phase 0, attribution (1.1), the verifier (Phase 4), and error injection (5.1).
