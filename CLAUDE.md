# CLAUDE.md: fi-credit-monitor

## What this is
A daily fixed-income and credit risk monitor for a bank-style bond portfolio, built on real public data, with AI commentary that is verified against computed numbers. It's a portfolio project for the BNY "Asset-Side AI Strategy" role (CIO / Credit Services Lending), whose posting stresses: applying AI to investment research, credit analysis, portfolio monitoring and reporting; **verifying AI outputs against source data and established analytical methods**; and documenting assumptions and limitations.

**Core principle: the LLM never does math.** The QuantLib engine computes every number. Agents read numbers only through tools. A verifier blocks any claim not backed by a tool output.

The task plan is in **PLAN.md**. Work through it in order, and tick the checkboxes as you go.

## Commands
```bash
source .venv/bin/activate
pytest -q                               # must stay green (no network or API key)
python -m fimon.cli all                 # fetch -> validate -> fundcheck -> risk -> changes -> credit for today
python -m fimon.cli fetch --date YYYY-MM-DD          # backfill a past business day (historical endpoint)
python -m fimon.cli fundcheck [--date YYYY-MM-DD]    # LQD duration/OAS vs published fund analytics
python -m fimon.cli changes [--from D0 --to D1]      # attribution, movers, relative value (also run by `all`)
python -m fimon.cli credit [--date D --top 40]       # issuer -> SEC CIK map, 10-K fundamentals, watchlist (also run by `all`)
python -m fimon.cli brief [--date D1 --from D0]      # agents write reports/<D1>/brief.md; needs LLM_MODEL, LLM_PRICE_*, API key
python -m fimon.cli slide [--date D1]                # reports/<D1>/summary.pptx from tool outputs + verified brief summary (no LLM)
python -m fimon.cli runlog                           # SQLite run log reports/runs.sqlite: import runs, print p50/p95 cost/latency
python -m evals.run_all                              # Phase 5 results table from evals/results/ (no LLM)
python -m evals.recheck [--json F | --compare OLD NEW]  # re-check recorded drafts with current verifier (no LLM)
python -m fimon.cli serve [--port 8000]              # local read-only dashboard over reports/ (127.0.0.1 only)
python -m fimon.cli fetch --lqd <csv> --govt <csv>   # if iShares blocks scripted download
python -m fimon.cli validate|risk [--date YYYY-MM-DD]
```

## Layout
```
fimon/data/sources.py   loaders: Treasury par curve XML, iShares holdings CSV, FRED OAS CSV, SEC XBRL
fimon/engine/bonds.py   BondSpec + per-bond analytics (yield, mod/mac duration, convexity, DV01)
fimon/engine/curve.py   TreasuryCurve (par -> log-linear discount), key-rate bumps, G/z-spread
fimon/engine/risk.py    Portfolio: summary, full-reval scenarios, key-rate DV01, bucket hedge
fimon/engine/attribution.py  day-over-day P&L: roll / curve / basis / spread / residual (full reval)
fimon/engine/movers.py  spread movers by issuer/sector, curve change, issuer_key (approximate)
fimon/engine/relval.py  robust spread-vs-ln(duration) fit, cheap/rich flags by sector or issuer curve
fimon/portfolio.py      holdings -> BondSpecs, coupon snapping, model portfolio ($600mm GOVT + $400mm LQD)
fimon/validate.py       engine vs iShares-published YTM/mod duration, mismatch classifier, fund-level check
fimon/credit/issuers.py      LQD issuer -> SEC CIK: hand-checked overrides, then exact/fuzzy title match
fimon/credit/issuer_map.csv  hand-checked overrides for the top 40 issuers (relationship, financial, verified date)
fimon/credit/fundamentals.py 10-K XBRL metrics with provenance, YoY changes, watchlist flags
fimon/agents/state.py   EngineState: day-1 Portfolio + day0->day1 Attribution + credit.json, built once per brief
fimon/agents/tools.py   tools (pure fns -> JSON, unit in key names), arg schemas, Toolbox (guard, timeout, ledger)
fimon/agents/ledger.py  EvidenceLedger (E1, E2, ..., with source + as_of) and RunGuard (12 calls + 4 calc, repeat stop, cost cap)
fimon/agents/calc.py    calc: safe ast evaluator over ledger references, unit tracking (writer cites calc entries for derived figures)
fimon/agents/graph.py   LangGraph: monitor <-> tools -> writer -> verify (max 2 revisions) -> publish | blocked
fimon/verify/claims.py    literal numeric anchors, citations and structured claim context
fimon/verify/verifier.py  field/unit/value, entity, direction, range-scope and group checks against the ledger; causal judge
fimon/agents/llm.py     LLM_MODEL=provider:model (openai | anthropic | bedrock), prices, timeouts, tracing switch
fimon/cli.py            fetch / validate / fundcheck / risk / changes / credit / brief / slide / runlog / all
fimon/verify/wording.py   deterministic wording rules: tenor binding, verb direction, levels, move phrases, mixed basis, superlatives
fimon/monitoring/freshness.py  data check: curve vs holdings dates, data age, multi-day spans, missing credit
fimon/monitoring/health.py     run-health footer (code-written) and run counts
fimon/monitoring/runlog.py     SQLite run log reports/runs.sqlite
fimon/report/slide.py   one-slide summary (python-pptx); numbers from tools, takeaways from the verified brief
fimon/web/api.py        dashboard data: report files -> JSON (NaN -> null), claim spans in the brief, run log, evals table
fimon/web/server.py     stdlib HTTP server, localhost only; static/ holds index.html, app.js (SVG charts, no CDN), app.css
evals/                  Phase 5: inject.py, tool_use.py + tool_gold.jsonl, judge.py, writer_errors.py, run_all.py, recheck.py (offline replay of recorded drafts); results/ committed
data/snapshots/<date>/  inputs per day (git-ignored)
reports/<date>/         outputs per day (git-ignored)
data/sample/            186-bond real sample for offline work (git-ignored)
```

## Hard rules
- **Never commit `data/` or `reports/`.** iShares data is for personal, non-commercial use only, and ICE/FRED data is copyrighted. Code only.
- **No number in any brief, slide or README may come from an LLM.** It has to trace to an engine or tool output.
- **Don't hide mismatches.** A mismatch is "explained" only if a specific, testable structure reproduces the benchmark; otherwise it stays "unexplained".
- **Use full revaluation for scenario P&L**, not duration approximations.
- **Add tests for every new engine function.** Keep `pytest -q` green.
- **Keep the README honest.** It leads with evaluation results; label sample numbers as sample.

## Gotchas already learned (don't rediscover these)
- **Public repo** (github.com/Somya2907/fi-credit-monitor, pushed 2026-12-15). History was rewritten before the first push (synthetic `tests/fixtures/ishares_snippet.csv`, no-reply author email) and once after it, at the owner's request, to drop Claude co-author lines (force-pushed, no forks yet). Don't rewrite pushed history unless the owner asks. **Commit messages: no `Co-Authored-By: Claude` line.** Repo-local `user.email` is the no-reply address. Test fixtures must be synthetic or public-domain (SEC); never copy rows from an iShares file.
- **iShares holdings URL** is `https://www.ishares.com/us/products/{pid}/{slug}/latest-holdings.csv` (LQD pid 239566, GOVT 239468). The old `1467271812596.ajax` URL returns an HTML page. File layout: 8 header lines (`Fund Holdings as of,"Dec 11, 2026"`), a blank line, the table starting `Name,...`, a blank line, then a legal disclaimer.
- **Historical holdings work** via `sources.ISHARES_HIST` (`get-fund-document?...asOfDate=YYYYMMDD`). It returns the **same CSV** as `latest-holdings.csv` (not Excel), and was identical for 11 Dec 2026. Use `fetch --date`.
- **iShares analytics settle T+0** (on the as-of date). Validation uses `ISHARES_SETTLEMENT_DAYS = 0`; risk keeps T+1. With T+1, short discount Treasuries are off by 2–4bp and bonds with a coupon between trade and T+1 are off in duration.
- **iShares YTM can lag its own price** (Japanese/Australian issuers). The classifier's stale-price rule needs the prior snapshot; `run_validate` picks it up automatically.
- **New issues can have a long first coupon**; the file doesn't say which. `BondSpec.long_first_coupon` merges the short stub. It's a validator rule only: making it the default breaks real short-stub bonds (Baker Hughes, Energy Transfer).
- **Fund-level analytics** (effective duration `modelOad`, OAS, avg YTM) are JSON embedded in the iShares product page, dated **one business day behind** holdings. `fetch` saves them to `data/snapshots/<their date>/fund_LQD.json`.
- **Curve time axis must be Actual/365F (`CURVE_DC`).** ActualActual(Bond) without a schedule counts whole months, which gave zero carry over a weekend. Fixed in Phase 1; `test_curve_time_axis_moves_daily` guards it.
- **CMT vs holdings pricing basis.** On a day rates move, GOVT bond yields can move 1–3bp less than CMT. Attribution has a `basis` component (median Treasury z-spread change by maturity bucket), and corporate spread moves are reported net of it (`dz_ex_basis_bp`). Don't call raw `dz_bp` a credit move.
- **Relative value vs sector mostly detects ratings** (none in the data). Issuer-curve RV holds credit fixed; robust σ is floored at 5bp.
- **FRED drops spoofed-browser and unknown custom User-Agents.** The stock `python-requests` UA works (`FRED_UA`).
- **iShares rounds coupons to 2dp** (1.375 -> 1.38). Treasury coupons are snapped to the nearest 1/8 in `snap_coupon`; corporate coupons can't be restored.
- **Bank fixed-to-float bonds:** iShares prices them to a call date one year before maturity. The validator detects this, and `apply_call_adjustments` re-models them to that date.
- **STRIPS:** iShares' "Mod. Duration" uses annual compounding, so ours is compared with their effective duration instead.
- **Treasury curve:** the 1.5-month bill duplicates the 2-month pillar, so it's skipped. Use log-linear discount: cubic schemes make key-rate bumps non-local.
- **Month-end maturities** need `endOfMonth=True` in the QuantLib Schedule (already handled), and the accrual date is passed as the issue date so first-coupon stubs are correct.
- **QuantLib 1.4x API:** `ql.BondFunctions.bondYield(bond, ql.BondPrice(px, ql.BondPrice.Clean), dc, comp, freq)`; price from yield is `bond.dirtyPrice(y, dc, comp, freq)`.
- **FRED** `fredgraph.csv?id=SERIES` returns columns `observation_date,SERIES`. ICE series only have about 3 years of history.
- **SEC XBRL tags change over time:** Apple stopped tagging `InterestExpense` after FY2023. Use the `XBRL_TAGS` fallbacks in `sources.py`, and report "not available" instead of estimating. SEC requires a User-Agent with a contact email (`SEC_USER_AGENT` in `.env`) and allows at most 10 requests per second.
- **SEC companyfacts serves standard taxonomies only.** Company-specific tags are missing (PG&E's D&A), IFRS filers have no `us-gaap` block (Novartis). Report "not available".
- **Full-year 10-K values:** pick facts with `form` 10-K and a ~1-year duration, match by period end date, latest `filed` wins (restatements). Don't fall back to an older year when a tag stops (Apple interest).
- **Prior-year EBITDA can be negative** (Boeing, Intel 2024): leverage is "not meaningful" and the YoY change is not available. Don't flag it as a leverage jump.
- **Name matching traps:** SEC titles include ADR/fund vehicles ("Citibank,N.A./ADR"), so `_VEHICLE` excludes them. Bond issuers are often finance subsidiaries; the override file records `relationship` (same entity / parent). Fuzzy matches below 0.92 are left unmapped.
- **QuantLib's evaluation date is global.** Attribution moves it between days, so `Toolbox` pins it to the as-of date before every tool call.
- **Tool outputs must be valid JSON** (`allow_nan=False`). pandas NaN leaks in from CSV-backed fields (e.g. missing tickers); `run_credit` writes None.
- **langchain-core 1.x:** `message.text` is a property (calling it is deprecated). Tests set `LANGSMITH_TRACING=false` in `conftest.py`, because `.env` turns tracing on and `load_dotenv` doesn't override variables that are already set.
- **Brief cost:** the monitor re-sends the conversation each turn, and the writer gets the ledger. The guard checks recorded spend before starting the next LLM call. One paid call can overshoot the cap. Verification keeps a completed draft and logs its failures even if the budget stops a revision.
- **Bedrock and the Anthropic SDK:** keep `anthropic[bedrock]>=1.17,<2` for Claude Opus 4.6. The working SDK sends `bedrock-2023-05-31`. SDK 2 sends `2026-10-21`, which this model rejects on Bedrock.
- **Bedrock prompt caching:** Opus 4.6 requires a prefix of at least 4,096 tokens. Set ephemeral `cache_control` on content blocks. With a Bedrock client, `ChatAnthropic` still reports `anthropic-chat` and its top-level kwarg is rejected by Opus 4.6. LangChain hoists the tool message's breakpoint onto its `tool_result` block. [AWS model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-opus-4-6.html)
- **Cache accounting:** LangChain includes cache reads and writes in total input. The guard charges ordinary input only on the remainder. Claude defaults to 0.1× input price for reads and 1.25× for five-minute writes. Override them with `LLM_CACHE_READ_MULTIPLIER` and `LLM_CACHE_WRITE_MULTIPLIER`. Anthropic lists these rates for the global Bedrock Opus 4.6 endpoint. [Anthropic list prices](https://assets.claude.com/a04aca860a54b7323e33f449706e9b43680e1346.pdf#page=8)
- **Verifier calls share the run budget.** Code reads the values, units and citations from the draft. The claim extractor identifies the field, entity and direction. The entailment judge sees only the outputs cited by each causal claim. A budget stop during verification records an unsupported finding and saves the blocked draft.
- **Verifier lessons from live runs (Dec 14):** the extractor's field is only a hint. Tenors arrive as "5y CMT" and "2y bucket". Subjects can be descriptive ("Total portfolio", "Treasury basis"), not records. Models attach directions to levels and put a spread's direction on its P&L field (opposite sign), so the move word decides when it is unambiguous. Every numeric tool key must end in its unit. Ranges ("4–5 bp from 2y through 30y") and group directions ("front end unchanged") must be checked over their whole `scope`, not one field. Opus 4.6 repeatedly writes the false "4–5 bp from 2y through 30y" (the 3y fell 3). "Unparsed" reports must quote a number, and a quote with no digits or number words is dropped. Parse "×", en-dash minus and "day-0". Unknown extraction keys are ignored, and a skipped anchor fails alone.
- **Phase 5 evaluation lessons (Dec 14):** the entailment judge is lenient on wording: it passes superlatives ("most stressed"), scope overstatements ("has no 10-K" when the data says only that SEC companyfacts has none), and a driver swapped inside a scenario description, as long as the numbers match. Put wording checks in code, not in the judge. Superlatives (`_superlatives`): evaluative ones ("most stressed") are unsupported; ranked ones must name the top-k cited values, within their own clause (split at ; / while / but). Mover outputs mix bases: `change_bp` is net of the Treasury basis, while `z_spread_day0/1_bp` are raw levels. "Tightened X bp to Y bp" must equal day1 − day0 (`_mixed_basis`). The shared claim parser does not read a "k" suffix ("$656k"). The tool-use scorer expands it itself, and ignores the movers' `n` argument. Judge labels in `reports/evals/judge_labels.csv` are Claude + Codex, not human: say so wherever the judge numbers appear.
- **Brief cost (Opus writer + Sonnet 4.6 verifier `VERIFIER_LLM_MODEL`):** ~$0.30 if the first draft passes, $0.39–0.42 with one revision, $0.51–0.59 with two. The $0.25 default cap cannot publish. Live runs used `LLM_COST_CAP_USD=0.50–0.75` for one run each. Sonnet 4.6 on Bedrock is `global.anthropic.claude-sonnet-4-6` (no `-v1`).
- **Live-run lessons (Dec 14, later):** one bad extraction item must never void the whole extraction (no direction, out-of-range ids: drop items one by one and log). The writer gets ranges wrong when it reads min/max off the tenors itself, so the curve tool gives `change_range_bp` per segment. Tenor spans in the text ("from 2y through 30y", "(2y through 30y)", "from 1y outward") decide range and group scope. A bracketed tenor binds to the number before it only when it stands alone ("(≈15y)"), not when it opens a span ("(1M through 1y)"). iShares truncates names, e.g. "CHARTER COMMUNICATIONS OPERATING L". Run briefs with a one-off `LLM_COST_CAP_USD=0.75` when two revisions are possible.
- **LangSmith:** `.env` has `LANGSMITH_TRACING=true` but an empty `LANGSMITH_API_KEY`, so `configure_tracing()` turns tracing off (an empty key gives 401s). Traces need a key from the user.
- **Slide QA:** LibreOffice isn't installed; `qlmanage -t -s 1800 -o <dir> deck.pptx` renders a PNG (it substitutes a serif font for Calibri/Cambria, so widths are approximate). Rendered table rows are ~0.3", so the layout uses 0.3" rows.
- **Dashboard claim marks:** a claim's `before` is the verifier parser's context with citations and labels ("2s10s") blanked out, so it is not a substring of the brief. `api.anchor_spans` re-runs `extract_numbers` on the sentence and marks the n-th occurrence. Older run records have no `before`; claims then map in text order. pandas wrote bare `NaN` into some report JSON: `api.clean` turns it into null, because browsers reject NaN in JSON.
- **Dashboard QA:** headless Chrome works for screenshots (`--headless=new --screenshot --virtual-time-budget=6000`). For clicks, start Chrome with `--remote-debugging-port` and drive it over CDP with Node 24's built-in WebSocket; no Playwright or Puppeteer is installed.
- **calc output must stay verifier-readable:** the result key is `value_<unit>` (`value` for a count), inputs are echoed as a list under `symbol` (not `name`, an entity field), and model text goes under `label`/`expression`, never a `_TEXT_FIELDS` key (`notes`, `rules`, `universe`, `description`), whose numbers would become evidence. There is no $k unit: usd/1000 is rejected. calc copies the record labels (issuer/ticker, or the by_sector key) when every input comes from the same record (`calc.record_labels`); without them a named claim citing only calc passed for any name, and citing the record too failed. Provenance (`source`, `as_of`) is stored beside `output` in the ledger entry, so the verifier ignores it.
- **Live run with calc (Dec 15):** a calc result over P&L or change inputs is `signed_value_<unit>` (and so are such echoed inputs), because a direction on a claim citing calc + its source was checked only against the source's signed fields. `abs()` and counts stay unsigned. Sonnet's causal judge can return a bare list `[{...}]`; `_request` reads it for a one-list schema (slicing { to } gave invalid JSON and failed every causal claim). The extractor can tag an asset-type number ("Treasury gains +$17.58mm") with entity "Portfolio": for a generic entity, the last words before the number since the previous number (`_local_subject`, from `before`) decide. A group's span comes only from its own clause (`_group_clause`); spans in other clauses exclude their tenors. Hedged flat ("little changed", `_NEAR_FLAT`) allows ≤1 bp, in its own clause only (`_near_flat`); plain "unchanged" stays exact.
- **Run 5 lessons (Dec 15):** a hint naming a real field without the number falls back (another unit: all cited values; another value: only the sentence's other cited entries, never the hinted entry's other fields, or "the 30y fell 5 bp" passes on the 5y). Comparator + a number stated in a cited rule text is a threshold (`_threshold`). A named curve segment takes `change_range_bp.<seg>.covers` as scope (`_segment_scope`); match the number as a token, since "3" is in "[E3]". **Before a paid rerun, test verifier changes with `python -m evals.recheck` on the archived runs** (archive each live run under `reports/evals/runs/<name>/`). A live re-verification costs ~$0.13 per draft (Sonnet extraction ~$0.10 + judge ~$0.03), not cents. Run 6 (published, 114/114): a group claim with no extracted entity can't find its own clause; `_group_spans` uses the sentence's only span only if it holds ≥ half the extracted scope (multi-clause sentences), else excludes its tenors. "Flat to slightly higher" = 0 to +1 bp (`_FLAT_TO_SLIGHTLY`). With no entity, a hedge counts only if no clause states a plain "unchanged"/"flat". Findings record `scope` for groups and ranges (from Dec 15 on), which `evals.recheck` uses.
- **Analytic DV01 vs full-reval DV01** differ by about 1% (yield-based vs curve-based). That's expected, and the README should explain it.

## Full-universe reference numbers (3,442 bonds, 2026-12-11, prior snapshot 2026-12-10)
- Validation: 87.8% match (Treasuries 100%, corporates 86.9%), with matched MAE of 0.33bp YTM and 0.0035y duration. 11.7% explained (365 call-1y, 31 stale price, 5 long first coupon, 2 option flag), 0.5% unexplained (18 bonds).
- LQD fund check (2026-12-10): reconstructed effective duration 7.588 vs published 7.589; z-spread 104.6bp vs OAS 100.8bp.
- Risk: MV $1,010mm, yield 5.35%, mod duration 6.45, DV01 $651k (full reval $656k), CS01 $313k. +100bp gives −$61.6mm; −100bp gives +$70.1mm.
- Changes 12-10 → 12-11 (3,440 bonds): total +$1.088mm = roll +0.443 / curve +2.909 / basis −1.558 / spread −0.706; max |residual| $0.002 per bond. Corporate spreads +2.3bp net of basis (+4.5bp vs CMT). RV: 258 cheap / 68 rich vs sector, 50 / 97 vs issuer curve.
- Credit: 528 issuers, 80.2% of weight mapped (override 47.89%, auto-exact 30.78%, auto-fuzzy 1.53%). Top 40: 31 non-financial, 28 ok, top 20 non-financial 20/20. Watchlist: Oracle, UnitedHealth, CVS, Intel, Boeing, PG&E, Charter. 1,632 numbers, all with provenance.

## Sample-run reference numbers (186 bonds, 2026-12-11; before the T+0 fix)
- Validation: 89.8% match (Treasuries 98.2%, corporates 86.0%), with matched MAE of 0.35bp YTM and 0.007y duration. 8.6% explained, 1.6% unexplained.
- Risk: MV $1,010mm, yield 5.34%, mod duration 6.38, DV01 $644k (full reval $650k), CS01 $317k. +100bp gives −$61.0mm; −100bp gives +$69.6mm.
