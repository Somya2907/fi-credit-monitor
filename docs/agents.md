# Agents and AI evaluation

Detail behind the [README](../README.md): how the brief is written and verified, what each evaluation measured, and the live-run history.

## The daily brief

`python -m fimon.cli brief --date 2026-12-11` has LLM agents write a one-page brief, under one rule: **the LLM never produces a number**. It learns numbers only by calling tools, and it can state a number only by citing the tool output that contains it.

```
monitor <-> tools  ->  writer  ->  verify  ->  publish
                          ^           |
                          +-----------+   failed claims sent back, at most 2 revisions, else blocked
```

- **Tools** (`fimon/agents/tools.py`) are plain functions over the engine state: portfolio summary, P&L attribution, spread movers, curve change, full-revaluation scenarios (standard or custom), hedge, relative value, the credit watchlist and issuer fundamentals. They return JSON with the unit in each key name (`_usd_mm`, `_bp`, `_x`), so the writer never converts units.
- **Evidence ledger:** each successful call becomes an entry (`E1`, `E2`, ...) with run id, tool, arguments, output, data source, as-of date and timestamp, saved as `ledger.jsonl`. The brief cites entries like `[E3]` and ends with an index of them, each line naming its source and dates (for example *iShares LQD and GOVT holdings with the US Treasury par yield curve, valued by the QuantLib engine; as of 2026-12-10 to 2026-12-11*). Source and date sit beside the output, so the verifier still checks only tool output.
- **calc** (`fimon/agents/calc.py`): the writer may not compute, so the monitor asks calc for derived figures: a difference or sum of P&L components, a share of the total, how many tenors fell. Inputs are references (`{"ref": "E2", "path": "portfolio.curve_usd_mm"}`; `[N]` and `[*]` index lists), never typed-in numbers. The expression is parsed with Python's `ast` and only + − × ÷, `abs`, `min`, `max`, `sum`, `mean`, `round`, `count`, `count_pos` and `count_neg` are evaluated; the only constants allowed are 0, 1, 2, 100, 1000, 1e6 and 1e9, for scaling. Units are tracked: adding bp to $mm, multiplying two measured quantities, or calling a $mm result "bp" is rejected; dividing usd by 1e6 gives usd_mm, and a ratio of like units times 100 gives pct. The result is stored as `value_<unit>`, with each input echoed under its own unit, so the verifier reads it like any tool output. calc has its own budget of 4 calls, separate from the 12 data-tool calls. A result belongs to a record only when every input is that record's own value: then it carries the record's labels (issuer and ticker, or the sector), so "Intel rose 0.9x" fails against a calc over Oracle's figures. A result mixing records (Oracle minus Intel) or portfolio totals has no label and is checked like any portfolio-level figure.
- **Monitor** decides what matters today and calls the tools. **Writer** drafts the brief from the ledger only.
- **Verifier** reads the draft's numbers, units and citations in code. A structured model response identifies the fields, entities and directions to check. The verifier checks those against cited ledger records and uses an entailment judge for causal statements. Every claim records a verdict and a reason.
- **Guards** limit data tool calls to 12 (plus 4 calc calls), stop repeated calls with identical arguments, set tool and model timeouts, and cap graph recursion at 25. The model budget is checked before each call against the configured prices and defaults to $0.25. A completed call can take the run over budget. A draft that needs revision when the budget is exhausted is saved with its failures.
- **Model** is set with `LLM_MODEL=bedrock:<model>`, `anthropic:<model>` or `openai:<model>` in `.env`. The default temperature is 0. Claude requests cache the monitor's conversation prefix and the evidence shared across writer revisions. `VERIFIER_LLM_MODEL` (with its own prices) runs claim extraction and causal judgment on a different model, so the writer's output is not checked by the writer itself. Every call is priced at its own model's rates against the one run budget.

**Live result (2026-12-14, December 11 brief).** Claude Opus 4.6 (monitor and writer) with Claude Sonnet 4.6 as the verifier, both on Bedrock, **published** in 108 s for $0.4196: 10 tool calls, one revision, and all 107 extracted claims verified in the final draft (numbers, directions, ranges, groups and causal statements). The first draft was sent back for one claim: "unchanged to +1 bp at the front end" was checked as *flat* across 1M–6M, and the 3M and 6M rose 1 bp. The revision gave each tenor separately.

**Live runs with the Phase 5–6 checks (2026-12-14, December 11 data):**
- **Run 1: blocked at the $0.60 cap.** It caught "fell 4–5 bp from 2y through 30y" again. Its other flags were false alarms, and one revision was lost to an extraction voided by a single item with no direction.
- **Run 2: blocked.** Every extraction was voided by one out-of-range sentence id.
- **Run 3: published** for $0.50 in 107 s, with one revision and 97/97 claims verified, run-health footer and slide included. Before it, the curve tool started returning precomputed ranges per curve segment, so the writer no longer reads min and max off the tenors. Its first draft gave the correct "3–5 bp".
- **Run 4 (2026-12-15, first run with calc and source dates): published** for $0.51 in 116 s, with one revision and 104/104 claims verified. The monitor made 10 data calls and 3 calc calls (curve + basis P&L, spread P&L as a share of the total, the watchlist count), and the writer cited all three; the 6 claims citing them verified. The revision was caused by verifier problems, not writer errors: a direction on a calc result cited with its source entry was checked only against the source's signed fields (fixed: calc results from P&L or change inputs are `signed_value_*`); the causal judge returned a bare JSON list, so every causal claim failed to parse (fixed: a bare list is read for a one-list schema); the extractor tagged "Treasury gains (+$17.58mm)" with the entity "Portfolio"; and it put the 2y in "front-end tenors were little changed" after the sentence had said 2y through 30y rallied. Both were fixed afterwards: when the extractor gives the aggregate ("Portfolio") but the words right before the number name an asset type ("as Treasury gains ("), the sentence's words decide; and a tenor span stated in another clause no longer becomes a group's scope, and its tenors are excluded from the group. Hedged flat words ("little changed", "barely moved", "broadly unchanged") now allow moves of up to 1 bp, in their own clause only; plain "unchanged" and "flat" stay exact.
- **Run 5 (2026-12-15, after those fixes): blocked** after two revisions, $0.70 in 159 s; 101 of 105 claims verified in the final draft. The earlier false alarms did not recur, and the writer again cited all 3 calc entries. The final draft's 4 failures were all verifier false alarms, from three new causes: (1) when the extractor's field hint names a real field that does not hold the number (`portfolio.total_usd_mm` for the +$1.35mm calc result; the echoed `$mm` input for the −64.89% result), the verifier checked only that field and did not fall back to the other cited values; (2) rule thresholds quoted from the watchlist's `rules` text ("hits the debt/EBITDA > 4x, EBIT/interest < 3x … rules") were checked against CVS's own metrics, and "< 3x" was read as a bound on every coverage value; (3) in draft 1, the extractor's scope for "the belly-to-long-end … rallied 3–5 bp" included the unchanged 4M, although the curve tool's `belly_and_long_end` segment lists the tenors it covers. Two flags in earlier drafts were correct by the rules: "all three watchlist rules" (a count the writer made itself) and "credit spreads widened broadly" cited only to the movers lists.
- **After run 5: three fixes, checked offline before any new paid run.** (1) A field hint that names a real field without the number falls back: to every cited value when the hinted field is in another unit, and only to the sentence's *other* cited entries when it holds a different value, so "the 30y fell 5 bp" stays wrong when the 30y fell 4 even though the 5y fell 5. (2) A number after a comparator ("> 4x", "below 3x") that a cited rule text states is checked as that rule's threshold. (3) A curve segment named in the text ("belly-to-long-end", "front end") takes its tenors from the curve tool's `change_range_bp.<segment>.covers` instead of the extractor's scope.
- **Offline re-check** (`python -m evals.recheck`, no model calls): every recorded draft's stored claim readings are re-checked against its own ledger with the current code. Over 46 drafts from 18 archived runs, the three fixes changed 15 verdicts, all from fail to pass, and none from pass to fail; errors caught before (the false "4–5 bp from 2y through 30y", the Phase 4 miss) are still caught. Run 5's final draft goes from 4 failures to 0, so it would have published; its earlier drafts keep only the flags that were correct. The replay found one bug in fix (3) before any money was spent: the low end "3" of "3–5 bp" matched the "[E3]" citation in another clause. Of the 15 changes, 2 are bogus anchors ("day-0" read as 0 by an old parser that the current one ignores) matching some zero-valued field under the unit fallback. Limits: a live extractor may read sentences differently from the stored readings, and scopes of groups and ranges are not stored, so those are re-checked only where a curve segment is named.
- **Run 6 (2026-12-15, after the run-5 fixes): published** for $0.51 in 113 s, with one revision and 114/114 claims verified. The monitor made 3 calc calls (curve + basis, the spread share of the total, and Oracle's year-over-year debt increase, which carried Oracle's issuer label), and every claim citing them verified. Draft 1 had two flags. One was correct: "Despite the leverage flag, spreads tightened −13.2 bp [E4]" cited only the movers list, which has no flag (the watchlist entry does). The other had the right verdict for the wrong reason: "the front end was flat to slightly higher" is contradicted by the 1y (−1 bp), but the verifier failed it on the 2y (−4 bp): the extractor gave the group no entity, so the verifier could not tell which clause was the group's and took the 2y–30y span from the other clause. Still open: a group claim with no extracted entity.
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

Known limits: the extractor chooses each range's or group's scope, so a scope that is too narrow can let a wrong claim through. Strict *flat* treats a 1 bp move as a change. Causal verdicts come from one model call; see [Evaluation details](#evaluation-details) for how often the judge agrees with reference labels, and how it errs.

Outputs are `reports/<date>/brief.md` (or `brief_blocked.md`), `ledger.jsonl`, `brief_run.json` and, for a published brief, `summary.pptx`. `brief_run.json` records status, tool calls, tokens, cost, latency, guard events, each draft and its claim verdicts.

## Run health and outputs

- **Run-health footer.** Every brief ends with a line written by code from the run record, for example *Run health: 10 tool calls · $0.42 · 108s · 0 failures · verifier 107/107 · data as of 12/11 close*. "Failures" are tool errors and guard stops; claims the verifier rejected are in the verifier count.
- **Data check.** Before the agents run, `fimon/monitoring/freshness.py` checks both days' snapshot metadata. It looks for a Treasury curve dated differently from the holdings, a snapshot holding another day's holdings, data more than one business day old when the brief runs, changes spanning more than one business day, and missing credit fundamentals. Any warning goes in the brief's header and the run record, so stale or mismatched inputs are never used silently. US holidays aren't modelled.
- **Run log.** Each brief is recorded in a SQLite table (`reports/runs.sqlite`). `python -m fimon.cli runlog` imports older runs and prints the log with publish rate, p50/p95 cost and latency, failures and verifier pass rate. Across the 14 live runs logged so far (most of them development runs on one day's data), the median cost was $0.52 and the median latency 121 s; 5 published and 9 were blocked.
- **One-slide summary.** `python -m fimon.cli slide` (also run after every published brief) writes `summary.pptx`. It shows the risk tiles, standard scenarios, bucket hedge, spread movers and credit watchlist, all taken from the same tool functions the agents call. The three takeaways are the published brief's summary bullets whose claims all passed the verifier, with citations removed. No LLM writes anything on the slide. If the brief wasn't published, the slide says there are no verified takeaways.
- **Tracing.** With `LANGSMITH_API_KEY` set, each brief's LangGraph run is traced to LangSmith with the run id, dates and models as metadata, so a trace can be matched to its `brief_run.json`. Without a key, tracing is switched off.

## Evaluation details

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
  - **What changed as a result:** the superlative and mixed-basis cases are now caught in code (see the mixed-basis and superlative notes below). The other two are reasons not to rely on the judge for wording.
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
