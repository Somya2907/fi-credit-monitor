# Fixed-Income & Credit Portfolio Monitor

A daily risk monitor for a bank-style bond portfolio ($600mm Treasuries + $400mm investment-grade corporates), built on **real public data**: Treasury curves, iShares holdings and SEC filings. LLM agents write a daily brief. Before it is published, every statement in it is checked against computed numbers.

> **Design principle: the AI never does the math.** A QuantLib engine computes every number and is validated bond by bond against iShares' published analytics. The agents read numbers only through tools. A verifier, mostly deterministic code, blocks any claim that doesn't match the tool output it cites.

---

## Evaluation

All results come from the full universe of 3,442 real bonds on 10–11 Dec 2026, and from live agent runs on that data. Details are in [docs/engine.md](docs/engine.md) and [docs/agents.md](docs/agents.md).

| Area | What was measured | Result |
|---|---|---|
| **Engine** | Bonds where a bullet model reproduces iShares' published YTM (±2bp) and modified duration (±0.05y) | **87.8%** (Treasuries 100%, corporates 86.9%); matched MAE **0.33bp** YTM, **0.0035y** duration |
| | Mismatches explained by a specific, tested structure (calls, stale prices, long first coupons) | 11.7%; **0.5% unexplained** (18 bonds). Those stay labelled unexplained |
| | LQD fund-level effective duration, rebuilt from the bonds | **7.588** vs published **7.589** |
| **Verifier** | Catch rate on injected errors (wrong number, flipped direction, swapped issuer, wrong tenor, invented cause); held-out seed | **70 / 76 (92%)** |
| | False alarms on clean drafts | **1 / 447 claims (0.2%)** after fixes, 7 / 448 (1.6%) before. Measured on the drafts the fixes came from, so not held out |
| **Tool use** | 24 portfolio-manager questions: right tool, right arguments, and an answer that matches the engine | Tools **24 / 24**, arguments **24 / 24**, answers **21 / 21** scored (+3 checked by hand) |
| **Causal judge** | Agreement with reference labels on 50 claims | **92%, Cohen's κ 0.84**. All 4 misses were the judge being too lenient. The labels came from two LLM reviewers, not a human |
| **Writer** | Errors in first drafts, before verification | **1.8 material errors per 100 claims** (11 drafts, adjudicated by Claude) |
| **Published briefs** | Errors that got through the verifier | 1 material + 1 minor in 3 briefs (Phase 4 verifier); none in the 2 most recent |
| **Run health** | 17 logged live runs | 7 published, 10 blocked. Median **$0.52** and **121 s** per run. Latest: published, **$0.51**, 113 s, **114 / 114 claims verified**, one revision. The run before it was blocked by verifier false alarms, fixed since ([details](docs/agents.md)) |

`python -m evals.run_all` prints the evaluation table from the saved results without calling a model.

---

## How it works

```mermaid
flowchart LR
    subgraph data["Real public data (fetched at run time)"]
        T[Treasury par curve]
        H[iShares LQD + GOVT holdings]
        S[SEC XBRL 10-K facts]
    end
    subgraph engine["QuantLib engine: all numbers"]
        V[Validation vs iShares]
        R[Risk: DV01, CS01, key rates, scenarios, hedge]
        A[Day-over-day P&L attribution]
        C[Credit fundamentals + watchlist]
    end
    subgraph agents["LLM agents: no numbers of their own"]
        M[Monitor: calls tools]
        L[(Evidence ledger E1, E2 ...)]
        W[Writer: drafts from the ledger, cites E#]
        X{Verifier: code checks + claim extraction + causal judge}
    end
    T & H --> V & R & A
    S --> C
    R & A & C --> M
    M --> L --> W --> X
    X -- failed claims, max 2 revisions --> W
    X -- all claims verified --> P[brief.md + summary.pptx]
    X -- still failing or over budget --> B[brief_blocked.md]
    P & B --> Log[(Run log: cost, latency, failures, pass rate)]
```

- **Engine** (`fimon/engine/`, `fimon/validate.py`, `fimon/credit/`)
  - Bond analytics on a bootstrapped Treasury par curve.
  - Key-rate DV01 and full-revaluation scenarios (no duration approximations).
  - A 2/5/10/30y bucket hedge.
  - Bond-by-bond P&L attribution into roll, curve, Treasury basis and spread.
  - Issuer leverage and coverage from SEC 10-K XBRL data, with the source of every number recorded.
- **Agents** (`fimon/agents/`): a LangGraph graph (monitor → tools → writer → verifier).
  - Tools return JSON with the unit in every key name.
  - Each tool call becomes a ledger entry that the brief cites, with its data source and as-of date.
  - Derived figures (a difference, a share, a count) come from a `calc` tool that evaluates an expression over references to earlier entries, never typed-in numbers, and checks units. Its result is a ledger entry like any other. In its first live brief the monitor made 3 calc calls (curve + basis P&L, the spread share of the total, the watchlist count), and the 6 claims citing them verified.
- **Verifier** (`fimon/verify/`)
  - **Code checks** numbers, units, directions and entities. It checks ranges and group statements ("front end unchanged") across every tenor they cover, and also checks mixed-basis moves and superlatives.
  - **A separate model** (Claude Sonnet 4.6; the writer is Claude Opus 4.6) identifies which field each number refers to, and judges whether the cited evidence supports each causal claim.
- **Guards:** a cost cap, a limit on tool calls, detection of repeated calls, and timeouts.
- **Monitoring** (`fimon/monitoring/`, `fimon/report/`)
  - A run-health footer on every brief.
  - A data-freshness check in the brief header.
  - A SQLite run log.
  - LangSmith tracing.
  - A one-slide PowerPoint summary, built only from tool outputs and verified takeaways.
- **Dashboard** (`fimon/web/`, `python -m fimon.cli serve`): a local, read-only web view of `reports/` (standard library server, no front-end dependencies, localhost only).
  - Tabs: overview, the AI brief, risk, day-over-day, credit, validation, and evaluation & runs.
  - In the brief, every number the verifier checked is underlined. Clicking one shows the extracted claim, its verdict and the source value; clicking an `E#` citation shows the tool call and its recorded output.
  - The credit tab shows each 10-K number with its XBRL tag, filing date and an EDGAR link.
  - The page computes nothing new: it formats files the engine and the verifier already wrote.

Full-universe output (3,442 bonds, 11 Dec 2026):
```
Portfolio 2026-12-11: MV $1,010mm | yield 5.35% | mod dur 6.45 | DV01 $651,414 | CS01 $313,326
  rates +100bp       -61.61mm  (-6.10%)
  rates -100bp       +70.14mm  (+6.95%)
  risk-off           +12.42mm  (+1.23%)   <- Treasuries +17.6mm offset corporates -5.2mm
P&L 12-10 -> 12-11: +$1.088mm = roll +0.443 / curve +2.909 / Treasury basis -1.558 / spread -0.706
```

---

## Data sources (all free, all real)

| Source | Used for | Notes |
|---|---|---|
| US Treasury daily par yield curve (home.treasury.gov XML) | Discount curve, G-spreads | No key |
| iShares LQD and GOVT holdings (`latest-holdings.csv`; past dates via BlackRock's `get-fund-document` endpoint) | Portfolio, and the validation benchmark | Personal, non-commercial use only: **downloaded at run time, never committed** |
| iShares fund page (LQD) | Fund-level effective duration and OAS | Latest values only, dated one business day behind holdings |
| FRED: ICE BofA US Corporate OAS by rating | Market context | ICE limits FRED history to 3 years |
| SEC EDGAR XBRL companyfacts and `company_tickers.json` | Issuer fundamentals and issuer → CIK mapping | Requires a User-Agent with a contact email; at most 10 requests per second |

`data/` and `reports/` are git-ignored. The repo ships code and evaluation results only.

---

## Limitations (model card)

- **Bullet model.**
  - Embedded options are not modelled with a lattice.
  - Bonds the validator classifies as priced to call are re-modelled to the call date.
  - Other callables use yield-to-maturity analytics and are reported separately.
  - The "option-adjusted" label (2 bonds) is a flag, not a reproduction.
- **The data doesn't say how the first coupon is structured.**
  - Off-cycle new issues pay either a short or a long first coupon. The engine assumes a short stub.
  - The validator labels a long first coupon only when that reproduces iShares (5 bonds).
- **Settlement.** Validation settles on the as-of date to match iShares; risk uses T+1.
- **Coupons rounded to 2dp by iShares.**
  - Treasury coupons are restored exactly (multiples of 1/8).
  - Corporate coupons can't be restored, which causes small yield errors on a few bonds.
- **Z-spread, not OAS.**
  - Spreads are measured on the CMT par curve and are not option-adjusted.
  - At fund level, the z-spread is 104.6bp vs LQD's published OAS of 100.8bp (10 Dec 2026).
- **Vendor prices and timing.**
  - For some Asia-Pacific issuers, iShares' published YTM reflects an earlier price than the one it publishes.
  - One-day attribution includes this pricing-time noise.
- **Position sizes** in the model portfolio are an assumption. The bonds, prices and weights within each fund are real.
- **Treasury basis.**
  - The curve is the CMT par curve, not one fitted to the Treasuries held.
  - Attribution keeps the Treasury-vs-CMT move out of credit, but static spread levels are still quoted vs CMT.
- **Issuer grouping is approximate.**
  - Bonds are grouped by a cleaned-up holding name (iShares truncates names at 34 characters).
  - Only the top 40 issuers have a hand-checked SEC mapping.
- **Credit fundamentals are annual and US GAAP only.**
  - They come from the latest 10-K, so they can be up to a year old.
  - IFRS filers and company-specific XBRL tags give "not available", never an estimate.
  - For subsidiary issuers, the ratios are the parent's.
  - Debt and interest definitions vary by filer.
  - The watchlist screens reported numbers. It is not a credit opinion.
- **Relative value has no ratings,** so sector flags mostly reflect credit quality. These are prompts to look, not trade signals.
- **Part of the verification relies on model judgments.**
  - The extractor proposes each claim's field and scope. Code overrides the scope when the text names tenors.
  - The causal judge is lenient on wording, so superlatives and moves on mixed bases are checked in code instead.
  - Superlatives are ranked only within the cited records, so a wider claim can pass.
  - The judge was calibrated against labels from two LLM reviewers, not a human.
- **Tool timeouts can't kill a running computation.** A timed-out tool is reported as failed and its late result is discarded.
- **Cost.**
  - A verified brief costs about $0.30 if the first draft passes, and $0.51–0.61 with two revisions (Opus 4.6 writing, Sonnet 4.6 verifying).
  - The code's default $0.25 cap can't publish one, so `.env.example` sets $0.60.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add your email for SEC_USER_AGENT; LLM_* settings and a key for the agents
pytest -q                         # 308 tests, no network or API key needed
python -m fimon.cli all           # fetch -> validate -> fund-level check -> risk -> changes -> credit
python -m fimon.cli fetch --date 2026-12-10   # backfill a past business day (attribution needs two)
python -m fimon.cli brief --date 2026-12-11   # agents write reports/<date>/brief.md and summary.pptx
python -m fimon.cli runlog                    # run log: p50/p95 cost and latency, failures, verifier pass rate
python -m evals.run_all                       # evaluation table from saved results (no model calls)
python -m fimon.cli serve                     # local dashboard at http://127.0.0.1:8000/ (read-only view of reports/)
```

If iShares blocks the scripted download:
1. Download the LQD and GOVT holdings CSVs from the fund pages.
2. Run `python -m fimon.cli fetch --lqd <csv> --govt <csv>`.

Outputs go to `reports/<date>/`:
- **Engine:** validation, risk, attribution, relative value and credit files.
- **Agents:** `brief.md` (or `brief_blocked.md`), `ledger.jsonl`, `brief_run.json` and `summary.pptx`.

---

## More detail

- [docs/engine.md](docs/engine.md) covers the engine:
  - the validation classifier and what it found (T+0 settlement, stale prices, calls);
  - the fund-level check;
  - P&L attribution and the Treasury basis;
  - credit mapping and the watchlist.
- [docs/agents.md](docs/agents.md) covers the agents:
  - the brief pipeline, its guards and cost;
  - each evaluation in detail;
  - the live-run history, including the error the verifier missed and how it was fixed.
- [PLAN.md](PLAN.md) is the step-by-step build plan; [ROADMAP.md](ROADMAP.md) summarises it.
