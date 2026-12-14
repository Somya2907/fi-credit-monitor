# Fixed-Income & Credit Portfolio Monitor

A daily risk monitor for a bank-style bond portfolio, built on **real public data** and designed so that every AI-written statement can be traced to a computed number.

> **Design principle:** the AI never does the math. A QuantLib engine computes every number and is validated bond-by-bond against analytics published by iShares. LLM agents (Day 2) only read the engine's outputs through tools, and a verifier blocks any claim that doesn't match.

---

## Validation results

The engine recomputes yield-to-maturity and modified duration for every holding from its published price, coupon and maturity, then compares them with **iShares' own published analytics**.

**Full universe: 3,442 bonds (all LQD + GOVT holdings, 11 Dec 2026)**

| Metric | Result |
|---|---|
| Bonds priced | 3,442 of 3,442 (0 unpriced; only cash and the money-market sweep are excluded) |
| Bonds where a bullet model reproduces iShares (YTM ±2bp **and** mod. duration ±0.05y) | **87.8%** (Treasuries **100.0%**, corporates 86.9%) |
| Mean absolute error on matched bonds | **0.33bp** YTM, **0.0035y** duration |
| Mismatches explained by a tested structure | 11.7% (breakdown below) |
| Unexplained | **0.5%** (18 bonds, 0.56% of LQD weight) |

| Classification | Bonds | Share | Test that reproduces iShares' number |
|---|---:|---:|---|
| match | 3,018 | 87.7% | Bullet model, YTM ±2bp and mod. duration ±0.05y |
| match (STRIPS, vs effective duration) | 3 | 0.1% | iShares' mod. duration for zeros uses annual compounding |
| explained: priced to call 1y before maturity | 365 | 10.6% | Bank fix-to-float / par-call bonds: duration to the call date within 0.10y |
| explained: iShares YTM reflects prior-day price | 31 | 0.9% | Our yield at the **previous day's** published price matches iShares' YTM within 2bp |
| explained: long first coupon (new issue) | 5 | 0.1% | Merging the short front stub into a long first coupon matches both YTM and duration |
| explained: option-adjusted | 2 | 0.1% | Flagged optionality (effective–modified gap > 0.25y); *not reproduced* |
| **unexplained** | **18** | **0.5%** | none (see below) |

*Sample (186-bond stratified sample, 11 Dec 2026, used for offline work): 89.8% match, 0.35bp / 0.007y MAE, 1.6% unexplained. These were measured before the settlement fix described below.*

**What the full run taught us:**
- **iShares settles on the as-of date (T+0), not T+1.** Validating at T+0 halved the matched duration error (0.0072y → 0.0035y) and fixed every Treasury mismatch: on a short note at a deep discount, three days of pull-to-par (Friday trade, Monday settlement) are worth 2–4bp of yield. It also fixed bonds whose coupon falls between trade and T+1 settlement. Validation uses T+0; the risk engine keeps the T+1 street convention.
- **iShares' YTM can lag its own price.** For 31 bonds from Japanese and Australian issuers (Westpac, SMFG, Nomura, BHP, Woodside…, plus Aflac, whose business is mostly in Japan), the price moved 0.09–0.37 points on 11 Dec while the published YTM did not; the previous day's price reproduces it. Checked against a backfilled 10 Dec snapshot.
- **The 18 unexplained bonds stay unexplained.** For 11 of them (APAC issuers), iShares' YTM lies *between* our yields at the prior-day and current prices, which suggests an intermediate pricing time. For 3 (Rio Tinto 2051, SMFG 2043, US Bancorp 2034), the published price didn't change but iShares' YTM moved by 1–2bp. Neither pattern reproduces the benchmark, so both are diagnostic notes in `validation_detail.csv`, not explanations. US Bancorp, like HSBC's 2036 fix-to-float bond, is also about 1y off in duration, and neither a 1y nor a 2y call reproduces it. The other 3: Canadian Pacific's 2115 century bond (duration 0.9y off), Rio Tinto 2053 (+2.8bp), and Orange 8.5% 2031 (−47bp). A 9.00% coupon would reproduce Orange's YTM and duration (it is consistent with rating step-ups), but the file lists 8.50%, and we can't verify the step-up from our sources.

**How mismatches are handled:** a mismatch is labelled *explained* only if a specific, testable structure reproduces iShares' number. For example, re-pricing a bank's fixed-to-float bond to a call date one year before maturity matches iShares' duration within 0.10y. Anything else stays *unexplained*. The bonds priced to call are re-modelled to their call date in the risk run, consistent with iShares.

**Fund-level check: LQD, 10 Dec 2026** (iShares publishes fund analytics one business day behind holdings, so the check uses the backfilled 10 Dec snapshot)

| Step | Effective duration |
|---|---:|
| Our bullet modified duration (to maturity, MV-weighted, 3,212 bonds) | 7.862 |
| Model 365 fix-to-float / par-call bonds to their call date | −0.118 → 7.744 |
| vs iShares' bond-level modified durations, MV-weighted | 7.743 |
| iShares' option adjustment (bond-level modified → effective) | −0.086 → 7.657 |
| Cash drag (0.9% cash and money market) | −0.069 → **7.588** |
| **Published LQD effective duration** | **7.589** |

The spread gap is only partly explained. Our MV-weighted z-spread (call-adjusted) is **104.6bp** against LQD's published **OAS of 100.8bp**: a 3.8bp gap. About 0.9bp would come from cash if the published OAS counts cash at zero spread (an assumption; iShares doesn't document this). The remaining ~2.9bp reflects model differences we can't separate with public data: OAS removes the value of embedded calls and is measured on BlackRock's Treasury curve, while ours is a z-spread on the bootstrapped CMT par curve. G-spread (vs the par yield at maturity) is 102.0bp bullet. Average YTM: ours 6.015% (bullet), published 6.01%. Details: `reports/<date>/fund_level_check.json`.

**Internal consistency checks** (all in `tests/`, 41 tests, no network):
- Key-rate DV01s sum to full-revaluation parallel DV01 (within 1%)
- Bucket hedge leaves zero residual DV01 in every hedge bucket
- Price↔yield round-trip, analytic DV01 vs ±1bp reprice
- Textbook cases: par bond yield = coupon; zero-coupon Macaulay duration = maturity
- Positive convexity: gain at −100bp exceeds loss at +100bp
- Real-bond regression tests for T+0 settlement, long first coupons, the stale-price rule (including a negative control) and the fund-level bridge
- P&L attribution: components sum to the actual change within $1 per bond; a pure curve shift gives zero spread P&L; a pure Treasury-basis move is kept out of credit; coupons paid between the dates are counted; an unchanged market earns one weekend of carry

---

## AI evaluation

The briefs are written by Claude Opus 4.6 and checked by a verifier that uses Claude Sonnet 4.6 for claim extraction and causal judgment. All results below are from live runs on 10–11 Dec 2026 data. `python -m evals.run_all` prints them from `evals/results/` without calling a model.

| What was measured | Result |
|---|---|
| **Verifier catch rate**, injected errors, held-out seed | **70 / 76 (92%)**: wrong number 16/16, fabricated cause 16/16, wrong tenor 11/12, flipped direction 14/16, swapped issuer or sector 13/16 |
| Verifier catch rate, development seed | 80 / 94 (85%) |
| **Verifier false alarms**, clean drafts | **1 / 447 claims (0.2%)** after fixes; 7 / 448 (1.6%) before them |
| **Tool use**, 24 portfolio-manager questions (Opus 4.6) | Right tool **24 / 24**, right arguments **24 / 24**, answers match the engine **21 / 21** scored + 3 checked by hand |
| **Causal judge** vs reference labels (50 claims) | **46 / 50 agree (92%, Cohen's κ 0.84)**. All 4 misses are lenient |
| **Writer**, first drafts before verification | 18 material + 9 minor errors in 11 drafts (**1.8 material errors per 100 claims**) |
| **Published briefs**, after the Phase 4 verifier | 1 material + 1 minor error in 3 briefs. The 2 most recent have none |

**How to read these numbers**

- **Error injection** (`evals/inject.py`) puts one error into a sentence of a clean verified brief, across five types. A wrong number must differ from every cited value of its unit by more than twice the tolerance. Development used seed 7. Seed 11 drew new error positions after the fixes, so it is held out for the errors only. The clean drafts (one per day, 12-10 and 12-11) were used in both runs. The 0.2% false-alarm rate was measured on the same drafts the fixes came from, so it is not held out. The remaining false alarm is a direction the extractor attached to "Treasury cash prices richened".
- **Remaining verifier misses** (held-out seed): a "not available" claim moved to another issuer, move words at sector level ("led sector tightening"), and range scopes the extractor drew too narrowly ("from 1y outward…").
- **Tool use** (`evals/tool_use.py`, `evals/tool_gold.jsonl`): as first scored, argument accuracy was 23/24 and answer accuracy 20/21. Both failures were bugs in the scorer, not the model: an optional result count (`n=1`) was treated as a wrong argument, and "$656k" wasn't parsed. The saved answers were re-scored with no new model calls. Claude checked the 3 answers that list items instead of numbers against the engine outputs: all were correct.
- **Judge calibration** (`evals/judge.py`): 30 real sentences from the briefs, 10 with an invented market cause and 10 with a swapped P&L driver.
  - **Who labelled them:** Claude and Codex labelled each claim separately, without seeing which ones had been altered. They agreed on 48 of 50 (κ 0.92), and the two disagreements were settled by re-reading the evidence. **No human labelled them**, so this measures agreement with careful LLM reviewers, not with an analyst.
  - **What the judge missed:** it caught all invented causes and 9 of 10 swapped drivers. Its 4 misses all passed claims that should fail. In each, the numbers match and the wording is wrong:
    - an unsupported superlative ("CVS is the most stressed"; the watchlist doesn't rank stress);
    - a scope overstatement ("SpaceX has no full-year 10-K"; the data says only that SEC's database has none);
    - a driver swapped inside a scenario description;
    - a spread change net of the Treasury basis joined to a raw spread level.
  - **What changed as a result:** the superlative and mixed-basis cases are now caught in code (see below). The other two are reasons not to rely on the judge for wording.
- **Writer error rate** (`evals/writer_errors.py`, `evals/writer_adjudication.json`):
  - **How errors were found:** Claude adjudicated the first draft of each of the 11 live runs from the logs. Every verifier flag was checked against its evidence, and the drafts were searched for the error patterns found. No human has reviewed this.
  - **The two grades:** *material* means false or unsupported. *Minor* means shorthand that claims more than the evidence shows.
  - **Material errors** (18):
    - false ranges, ×5 ("fell 4–5 bp from 2y through 30y"; the 3y fell 3);
    - counts the writer made itself, ×5 ("seven issuers");
    - "most stressed", ×4;
    - "front-end rates were unchanged", ×2;
    - a mixed-basis spread move, ×1;
    - a wrong citation, ×1.
  - **Minor errors:** the SpaceX 10-K wording, ×9.
  - The rate per 100 claims uses the 9 first drafts with a claim log (944 claims).
- **Mixed-basis check, added from this evaluation:** "ORACLE tightened 13.2 bp to 372.9 bp" joined a change net of the Treasury basis to a raw z-spread level; the raw move was 10.9 bp. The verifier now compares a change joined to a level with the move between the cited day-0 and day-1 levels. It flags that sentence in all 3 drafts of its run and nothing else in the 1,106 logged sentences. It hasn't yet been through a live brief.
- **Superlative check, added from this evaluation:**
  - **Rankings nothing in the data measures** ("most stressed", "riskiest") are unsupported, and the writer is told to name the metric instead.
  - **Rankings on a cited metric** ("largest tightener", "largest key-rate DV01 exposures are in the 20y and 30y", "largest watchlist name") must name the items that hold the top values among the cited records.
  - **On the logs:** it flags "most stressed" in the 4 drafts where it appeared. It verifies the other 26 distinct ranked superlatives in the logged drafts, and raises no false alarms.
  - **Limit:** it ranks only within the cited evidence. "LQD's largest issuer", checked against the 7-name watchlist, passes even though the watchlist doesn't cover all of LQD.
- **Cost of Phase 5:**
  - Error injection: $1.72 (development seed), $1.46 (held-out seed), and up to $2 for a run that crashed (cost not recorded).
  - Clean re-check: $0.48.
  - Judge scoring: $0.22.
  - Tool use: $0.68.

---

## What it computes

Model portfolio: **$600mm Treasuries (GOVT holdings) + $400mm IG corporates (LQD holdings)**. These are real bonds at real prices; only the position sizes are an assumption.

| Output | Method |
|---|---|
| Yield, modified duration, convexity, DV01 | QuantLib, street conventions (30/360 corporates, Act/Act Treasuries, semiannual) |
| Treasury curve | Treasury daily par curve bootstrapped to a log-linear discount curve |
| Credit spreads | G-spread (vs interpolated par curve) and z-spread (vs zero curve) per bond |
| CS01 | Spread sensitivity of corporate holdings |
| Key-rate DV01 | Triangular bumps at 6m, 1, 2, 3, 5, 7, 10, 20 and 30y, with full revaluation |
| Scenarios | ±100bp parallel, bear steepener, bull flattener, spreads +30%, risk-off; full revaluation, no duration approximations |
| Hedge | Single 10y DV01 hedge, plus a 2/5/10/30y bucket hedge that neutralises each bucket |

Full-universe output (3,442 bonds, 11 Dec 2026):
```
Portfolio 2026-12-11: MV $1,010mm | yield 5.35% | mod dur 6.45 | DV01 $651,414 | CS01 $313,326
  rates +100bp       -61.61mm  (-6.10%)
  rates -100bp       +70.14mm  (+6.95%)
  bear steepener     -18.64mm  (-1.85%)
  bull flattener     +19.68mm  (+1.95%)
  spreads +30%       -10.30mm  (-1.02%)
  risk-off           +12.42mm  (+1.23%)   <- Treasuries +17.6mm offset corporates -5.2mm
  Bucket hedge (short face): 2y $291mm | 5y $326mm | 10y $258mm | 30y $169mm
```
Full-revaluation DV01 is $655,630, 0.65% above the analytic (yield-based) $651,414. That's expected: analytic DV01 shifts each bond's own yield, while full revaluation shifts the Treasury par curve and re-bootstraps it, holding z-spreads fixed.

### What changed, and why (10 → 11 Dec 2026)

`python -m fimon.cli changes --from 2026-12-10 --to 2026-12-11` attributes the day's P&L bond by bond, by full revaluation, with positions fixed at day-0 face (3,440 bonds held both days; 2 new LQD issues reported separately):

| Component | P&L | What it is |
|---|---:|---|
| roll | +$0.443mm | Carry and roll-down: reprice at day 1 on an unchanged curve and spread, plus coupons received. A one-line check, yield × MV × 3/365, gives $0.444mm |
| curve | +$2.909mm | CMT par curve moved: 2y −4bp, 5y −5bp, 10y −5bp, 30y −4bp (2s10s −1bp, 5s30s +1bp) |
| basis | −$1.558mm | Actual Treasury prices moved less than CMT (by 1.4–3.0bp, by maturity) |
| spread | −$0.706mm | Credit: corporate spreads widened 2.3bp (MV-weighted), net of the Treasury basis |
| residual | −$0.0004 | Reconciliation: largest per-bond residual $0.002 |
| **total** | **+$1.088mm** | Actual change in value, coupons included |

**Why the basis term exists.** The Treasury's CMT curve and the holdings files price at different times and from different sources. On 11 Dec, GOVT bond yields fell 1–3bp less than CMT at every maturity, both from the published prices and from iShares' own YTMs. Without a basis term, that gap would show up as a 2bp cheapening of every Treasury and would double corporate spread widening (4.5bp vs CMT, 2.3bp net). With it, the Treasuries' leftover spread P&L is −$5.8k.

The same command reports spread movers by issuer and sector, and relative value. For movers, each group counts bonds whose published analytics had a pricing-time issue in validation: 4 of 4 Woodside and 7 of 8 Nomura bonds among the "tightest" issuers, for example. Relative value fits z-spread against ln(duration) with a robust (Huber) regression, in two ways:
- **vs sector:** 258 cheap / 68 rich. Without ratings in the data, these flags mostly pick out credit quality.
- **vs the issuer's own curve:** 50 cheap / 97 rich, for issuers with at least 5 bonds. Credit quality is held fixed here, so flags point at the bond itself.

Outputs: `reports/<date>/changes.json`, `attribution.csv`, `relative_value.csv`.

### Credit fundamentals (11 Dec 2026 holdings)

`python -m fimon.cli credit` maps LQD issuers to SEC filers and computes leverage and coverage from 10-K XBRL data, for the 40 largest issuers by weight.

**Mapping.** All 528 LQD issuers are matched against SEC's `company_tickers.json` by normalised name. The 40 largest have a hand-checked override in `fimon/credit/issuer_map.csv` that records the CIK, whether the bond issuer is the filer itself or a subsidiary of it (e.g. T-Mobile USA → T-Mobile US, Charter Operating → Charter Communications), and the date it was checked. Results by share of LQD weight:

| Method | Weight |
|---|---:|
| Hand-checked override | 47.89% |
| Automatic exact name match (unchecked) | 30.78% |
| Automatic fuzzy match ≥ 0.92 (unchecked) | 1.53% |
| Not mapped | 18.53% |

Unmapped issuers are listed, not guessed. In the top 40 only Paramount Skydance is unmapped: the candidate filer (Skydance Corp) has a different SEC title and its filings split the year at the merger.

**Metrics** (latest full fiscal year from the 10-K, plus the prior year): total debt, EBITDA (operating income + D&A), debt/EBITDA, EBIT/interest, net debt and year-over-year changes. Each value records the XBRL tag used, the fiscal period, the filing date and the accession number. Ratios and changes name the metrics they're derived from. When the tags aren't there, the value is "not available", never estimated. Banks, brokers and finance companies (9 of the top 40) are excluded from these ratios, because debt funds their balance sheet.

**Acceptance:** fundamentals for **20 of the top 20** non-financial issuers, and 28 of the 31 in the top 40. All 1,632 numbers in `credit.json` trace to a filing or to sourced inputs. Tests check this on a cached Merck companyfacts file and on synthetic edge cases; the full report was checked with the same walk.

**Watchlist** (debt/EBITDA > 4x, EBIT/interest < 3x, or debt/EBITDA up more than 1x year over year):

| Issuer | LQD weight | FY end | Debt / EBITDA | YoY change | EBIT / interest | z-spread | Rules hit |
|---|---:|---|---:|---:|---:|---:|---|
| Oracle | 2.03% | 2026-05-31 | 4.33x | +0.45x | 4.48x | 373bp | debt/EBITDA > 4x |
| UnitedHealth | 1.24% | 2025-12-31 | 3.33x | +1.24x | 4.74x | 90bp | up > 1x YoY |
| CVS Health | 0.86% | 2025-12-31 | 6.97x | +1.75x | 1.49x | 105bp | all three |
| Intel | 0.75% | 2025-12-27 | 4.91x | n/a¹ | −2.03x | 170bp | > 4x; < 3x |
| Boeing | 0.69% | 2025-12-31 | 8.68x | n/a¹ | 1.63x² | 108bp | > 4x; < 3x |
| PG&E | 0.64% | 2025-12-31 | n/a³ | n/a³ | 1.57x | 133bp | < 3x |
| Charter Communications | 0.61% | 2025-12-31 | 4.43x | +0.08x | 2.59x² | 247bp | > 4x; < 3x |

¹ Prior-year EBITDA was negative, so prior leverage is "not meaningful". ² Cash interest paid, used as a proxy because the issuer doesn't tag interest expense; labelled as such in the output. ³ PG&E reports D&A under a company-specific tag, which SEC companyfacts doesn't serve.

Not available in the top 40: Novartis (files under IFRS), Paramount Skydance (not mapped) and SpaceX (no full-year 10-K yet). Apple is partial: it stopped tagging interest expense after FY2023.

The watchlist is a screen on reported numbers, not a credit opinion. The z-spread column puts it next to market pricing: the same flags come with spreads from 90bp (UnitedHealth) to 373bp (Oracle).

Outputs: `reports/<date>/credit.json`, `issuer_map.csv`.

### Agents: the daily brief

`python -m fimon.cli brief --date 2026-12-11` has LLM agents write a one-page brief, under one rule: **the LLM never produces a number**. It learns numbers only by calling tools, and it can state a number only by citing the tool output that contains it.

```
monitor <-> tools  ->  writer  ->  verify  ->  publish
                          ^           |
                          +-----------+   failed claims sent back, at most 2 revisions, else blocked
```

- **Tools** (`fimon/agents/tools.py`) are plain functions over the engine state: portfolio summary, P&L attribution, spread movers, curve change, full-revaluation scenarios (standard or custom), hedge, relative value, the credit watchlist and issuer fundamentals. They return JSON with the unit in each key name (`_usd_mm`, `_bp`, `_x`), so the writer never converts units.
- **Evidence ledger:** each successful call becomes an entry (`E1`, `E2`, ...) with run id, tool, arguments, output and timestamp, saved as `ledger.jsonl`. The brief cites entries like `[E3]` and ends with an index of them.
- **Monitor** decides what matters today and calls the tools. **Writer** drafts the brief from the ledger only.
- **Verifier** reads the draft's numbers, units and citations in code. A structured model response identifies the fields, entities and directions to check. The verifier checks those against cited ledger records and uses an entailment judge for causal statements. Every claim records a verdict and a reason.
- **Guards** limit tool calls to 12, stop repeated calls with identical arguments, set tool and model timeouts, and cap graph recursion at 25. The model budget is checked before each call against the configured prices and defaults to $0.25. A completed call can take the run over budget. A draft that needs revision when the budget is exhausted is saved with its failures.
- **Model** is set with `LLM_MODEL=bedrock:<model>`, `anthropic:<model>` or `openai:<model>` in `.env`. The default temperature is 0. Claude requests cache the monitor's conversation prefix and the evidence shared across writer revisions. `VERIFIER_LLM_MODEL` (with its own prices) runs claim extraction and causal judgment on a different model, so the writer's output is not checked by the writer itself. Every call is priced at its own model's rates against the one run budget.

**Live result (2026-12-14, December 11 brief).** Claude Opus 4.6 (monitor and writer) with Claude Sonnet 4.6 as the verifier, both on Bedrock, **published** in 108 s for $0.4196: 10 tool calls, one revision, and all 107 extracted claims verified in the final draft (numbers, directions, ranges, groups and causal statements). The first draft was sent back for one claim: "unchanged to +1 bp at the front end" was checked as *flat* across 1M–6M, and the 3M and 6M rose 1 bp. The revision gave each tenor separately.

**Live runs with the Phase 5–6 checks (2026-12-14, December 11 data):**
- **Run 1: blocked at the $0.60 cap.** It caught "fell 4–5 bp from 2y through 30y" again. Its other flags were false alarms, and one revision was lost to an extraction voided by a single item with no direction.
- **Run 2: blocked.** Every extraction was voided by one out-of-range sentence id.
- **Run 3: published** for $0.50 in 107 s, with one revision and 97/97 claims verified, run-health footer and slide included. Before it, the curve tool started returning precomputed ranges per curve segment, so the writer no longer reads min and max off the tenors. Its first draft gave the correct "3–5 bp".
- **Fixes after each run:** each problem got a fix and a regression test:
  - extraction items with no direction or an unknown id are dropped one at a time;
  - a range's or group's tenor scope is taken from the tenors named in the text;
  - "unchanged to +1 bp" is read as a range;
  - approximate bucket tenors ("≈1y") match the nearest bucket;
  - issuer names truncated by iShares still match.
- **The revision in run 3:** all 5 of its first-draft flags came from the last two causes in that list (scope and truncated names), plus a tenor-binding regression that the same fixes introduced. All three were fixed after the run.
- **Not yet measured:** the clean-draft false-alarm rate with these fixes.

How it got there (eight live runs with this verifier, all on the same day's data):

- **It catches real writer errors.** Opus 4.6 wrote "CMT yields fell 4–5 bp from 2y through 30y" in the first draft of 5 of the 9 live briefs. It is false: the 3y fell 3 bp. The earlier Phase 3 citation check **published it**, because both numbers appear in the cited entry. The Phase 4 verifier flagged it each of the 4 times it appeared, by checking every tenor in the range's scope. It also caught counts the writer made up ("seven issuers", "all three rules") and a yield move cited to the P&L entry instead of the curve entry.
- **It also missed one.** One run published "Front-end rates were unchanged [E3]" while the 3M and 6M rose 1 bp and the 1y fell 1 bp. The claim had been checked against the 1M tenor alone. Directional claims about a group now carry a scope, and every member must move as stated (`test_group_direction_holds_for_every_member` reproduces the miss).
- **False alarms came from the verifier, not the writer.** The first run flagged 13 correct claims, and the first Sonnet runs flagged more. The causes were tenors written as "5y CMT", a tool key with its unit in the middle, field hints pointing at another entry's layout, descriptive subjects ("Total portfolio", "Treasury basis") treated as records, directions attached to levels, quoted "unparsed" words with no number in them, "×" for "x", an en dash as a minus sign, and stray keys that voided a whole extraction. Each fix has a regression test that also checks that the error it guards against still fails.
- **Cost.** One verification pass (claim extraction plus causal judgment) measured $0.10–0.13 on Sonnet 4.6. On Opus 4.6, extraction alone measured $0.11 in its one live call. Extraction is output-heavy (3,300–4,900 tokens for about 100 claims). Monitor plus writer measured $0.15–0.19. A brief that passes first time costs about $0.30, one revision $0.39–0.42, and two revisions $0.51–0.61. **The code default $0.25 cap cannot publish a verified brief.** `.env.example` sets `LLM_COST_CAP_USD=0.60`, which covers two revisions; the earlier runs used one-off caps of $0.50–0.75.

Known limits: the extractor chooses each range's or group's scope, so a scope that is too narrow can let a wrong claim through. Strict *flat* treats a 1 bp move as a change. Causal verdicts come from one model call; see [AI evaluation](#ai-evaluation) for how often the judge agrees with reference labels, and how it errs.

Outputs are `reports/<date>/brief.md` (or `brief_blocked.md`), `ledger.jsonl`, `brief_run.json` and, for a published brief, `summary.pptx`. `brief_run.json` records status, tool calls, tokens, cost, latency, guard events, each draft and its claim verdicts.

### Run health and outputs

- **Run-health footer.** Every brief ends with a line written by code from the run record, for example *Run health: 10 tool calls · $0.42 · 108s · 0 failures · verifier 107/107 · data as of 12/11 close*. "Failures" are tool errors and guard stops; claims the verifier rejected are in the verifier count.
- **Data check.** Before the agents run, `fimon/monitoring/freshness.py` checks both days' snapshot metadata. It looks for a Treasury curve dated differently from the holdings, a snapshot holding another day's holdings, data more than one business day old when the brief runs, changes spanning more than one business day, and missing credit fundamentals. Any warning goes in the brief's header and the run record, so stale or mismatched inputs are never used silently. US holidays aren't modelled.
- **Run log.** Each brief is recorded in a SQLite table (`reports/runs.sqlite`). `python -m fimon.cli runlog` imports older runs and prints the log with publish rate, p50/p95 cost and latency, failures and verifier pass rate. Across the 11 live runs so far (8 of them development runs on one day's data), the median cost was $0.52 and the median latency 122 s.
- **One-slide summary.** `python -m fimon.cli slide` (also run after every published brief) writes `summary.pptx`. It shows the risk tiles, standard scenarios, bucket hedge, spread movers and credit watchlist, all taken from the same tool functions the agents call. The three takeaways are the published brief's summary bullets whose claims all passed the verifier, with citations removed. No LLM writes anything on the slide. If the brief wasn't published, the slide says there are no verified takeaways.
- **Tracing.** With `LANGSMITH_API_KEY` set, each brief's LangGraph run is traced to LangSmith with the run id, dates and models as metadata, so a trace can be matched to its `brief_run.json`. Without a key, tracing is switched off.

---

## Data sources (all free, all real)

| Source | Used for | Notes |
|---|---|---|
| US Treasury daily par yield curve (home.treasury.gov XML) | Discount curve, G-spreads | No key |
| iShares LQD and GOVT holdings (`latest-holdings.csv`; past dates via BlackRock's `get-fund-document` endpoint) | Portfolio, and the validation benchmark | Personal, non-commercial use only: **downloaded at run time, never committed**. The historical endpoint returns the same CSV, identical to the latest file for the same date (checked 11 Dec 2026) |
| FRED: ICE BofA US Corporate OAS by rating | Market context | ICE limits FRED history to 3 years. FRED drops spoofed-browser User-Agents, so the loader uses the stock `python-requests` one |
| iShares fund page (LQD) | Fund-level effective duration and OAS for the fund-level check | Latest values only, dated one business day behind holdings |
| SEC EDGAR XBRL companyfacts and `company_tickers.json` | Issuer fundamentals and issuer → CIK mapping | Requires a User-Agent with a contact email; cached locally (7 days), at most 10 requests per second |

`data/` and `reports/` are git-ignored. The repo ships code only.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add your email for SEC_USER_AGENT
pytest -q                         # 77 tests, no network or API key needed
python -m fimon.cli all           # fetch -> validate -> fund-level check -> risk -> changes -> credit
python -m fimon.cli fetch --date 2026-12-10   # backfill a past business day (second snapshot)
python -m fimon.cli changes --from 2026-12-10 --to 2026-12-11   # attribution, movers, relative value
python -m fimon.cli credit --date 2026-12-11   # issuer mapping, XBRL fundamentals, watchlist
python -m fimon.cli brief --date 2026-12-11    # agents write the brief (set LLM_* and an API key in .env)
```

If iShares blocks the scripted download, open the fund page, click **"Download latest fund holdings CSV"** for LQD and GOVT, and run:
```bash
python -m fimon.cli fetch --lqd ~/Downloads/LQD_holdings.csv --govt ~/Downloads/GOVT_holdings.csv
python -m fimon.cli validate && python -m fimon.cli risk
```

Results are written to `reports/<date>/`: `validation_summary.json`, `validation_detail.csv` (with an explanation and a diagnostic note per bond), `fund_level_check.json`, `risk_report.json`, `bond_analytics.csv`, and (from `changes` and `credit`) `changes.json`, `attribution.csv`, `relative_value.csv`, `credit.json` and `issuer_map.csv`. Validation runs the stale-price check only when an earlier snapshot exists.

---

## Limitations (model card)

- **Bullet model.** Embedded options are not modelled with a lattice. Bonds that the validator classifies as priced-to-call are re-modelled to that date. Other callables use yield-to-maturity analytics and are reported separately. The "option-adjusted" label (2 bonds) is a flag, not a reproduction.
- **First-coupon structure is not in the data.** Off-cycle new issues pay either a short or a long first coupon, and the holdings file doesn't say which. The engine assumes a short stub; the validator identifies long first coupons only when that reproduces iShares (5 bonds), and the risk run doesn't re-model them (the effect is under 0.07y of duration on 5 bonds).
- **Settlement.** Validation settles on the as-of date to match iShares; risk uses T+1. The difference is a few days of carry and accrued interest.
- **Coupons rounded to 2dp by iShares.** Treasury coupons are restored exactly (multiples of 1/8). Corporate coupons cannot be, which causes small yield errors on a few bonds.
- **G-spread / z-spread vs OAS.** Our spreads are not option-adjusted, and they're measured on the CMT par curve. Fund-level z-spread is 3.8bp above LQD's published OAS (10 Dec 2026); see the fund-level check.
- **Bills on the curve.** Sub-1y par yields are treated as single-cash-flow instruments; the 1.5-month point is dropped because it duplicates the 2-month pillar.
- **Vendor prices and timing.** iShares prices are third-party vendor prices. For some Asia-Pacific issuers, the published YTM reflects a different (earlier) price than the published price; see the validation results.
- **Position sizes** in the model portfolio are an assumption; bonds, prices and weights within each fund are real.
- **Treasury basis.** The curve is the CMT par curve, not one fitted to the Treasuries held. Attribution measures how actual Treasury prices moved relative to CMT (bucket medians by maturity) and keeps that out of credit. Static spread levels are still quoted vs CMT.
- **Issuer grouping is approximate.** Movers and issuer-curve relative value group bonds by a cleaned-up holding name (iShares truncates names at 34 characters). Only the top 40 issuers have a hand-checked SEC mapping. The automatic name matches (see the credit mapping table) are not checked.
- **Credit fundamentals are annual and US GAAP only.** They come from the latest 10-K (10-Q data is not used yet), so they can be up to a year old. IFRS filers (e.g. Novartis) and company-specific XBRL tags (e.g. PG&E's D&A) give "not available". For subsidiary issuers the ratios are the parent's consolidated figures.
- **Claim extraction and causal review depend on model judgments.** Numeric, unit, direction, range, group and mixed-basis comparisons run in code. The extractor chooses each claim's field and scope, and the entailment judge is lenient on wording: it passed an unsupported superlative, a scope overstatement and a driver swapped inside a scenario description. Superlatives are checked in code, but only within the cited records, so a wider claim ("LQD's largest issuer" from the watchlist alone) passes. The judge was calibrated against labels from two LLM reviewers, not a human.
- **Tool timeouts can't kill a running computation.** Python threads can't be stopped: a timed-out tool is reported as failed, and its result is discarded when it finishes.
- **Debt and interest definitions vary by filer.** Total debt uses the combined debt tag where it's filed, otherwise long-term plus current debt; leases are included only if the filer tags them that way. Where interest expense isn't tagged, cash interest paid is used and labelled as a proxy.
- **Relative value has no ratings.** Sector flags mostly reflect credit quality; issuer-curve flags also catch structural differences (e.g. subordinated vs senior bank bonds) and low-coupon long bonds. Robust σ is floored at 5bp so quote noise isn't flagged. These are prompts to look, not trade signals.
- **One-day attribution includes pricing-time noise.** For bonds whose published analytics lag their price (see validation), day-over-day spread changes partly reflect when each day's price was struck.

---

## Roadmap

See [PLAN.md](PLAN.md) for the step-by-step build plan, and [ROADMAP.md](ROADMAP.md) for the summary: day-over-day P&L attribution, credit fundamentals from XBRL, LLM agents with tool calling, the claim verifier and its error-injection evaluation, and run-health monitoring.
