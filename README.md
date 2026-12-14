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
- **vs the issuer's own curve:** 50 cheap / 98 rich, for issuers with at least 5 bonds. Credit quality is held fixed here, so flags point at the bond itself.

Outputs: `reports/<date>/changes.json`, `attribution.csv`, `relative_value.csv`.

---

## Data sources (all free, all real)

| Source | Used for | Notes |
|---|---|---|
| US Treasury daily par yield curve (home.treasury.gov XML) | Discount curve, G-spreads | No key |
| iShares LQD and GOVT holdings (`latest-holdings.csv`; past dates via BlackRock's `get-fund-document` endpoint) | Portfolio, and the validation benchmark | Personal, non-commercial use only: **downloaded at run time, never committed**. The historical endpoint returns the same CSV, identical to the latest file for the same date (checked 11 Dec 2026) |
| FRED: ICE BofA US Corporate OAS by rating | Market context | ICE limits FRED history to 3 years. FRED drops spoofed-browser User-Agents, so the loader uses the stock `python-requests` one |
| iShares fund page (LQD) | Fund-level effective duration and OAS for the fund-level check | Latest values only, dated one business day behind holdings |
| SEC EDGAR XBRL companyfacts | Issuer fundamentals (Day 2) | Requires a User-Agent with a contact email |

`data/` and `reports/` are git-ignored. The repo ships code only.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add your email for SEC_USER_AGENT
pytest -q                         # 41 tests, no network needed
python -m fimon.cli all           # fetch today's data -> validate -> fund-level check -> risk report
python -m fimon.cli fetch --date 2026-12-10   # backfill a past business day (second snapshot)
python -m fimon.cli changes --from 2026-12-10 --to 2026-12-11   # attribution, movers, relative value
```

If iShares blocks the scripted download, open the fund page, click **"Download latest fund holdings CSV"** for LQD and GOVT, and run:
```bash
python -m fimon.cli fetch --lqd ~/Downloads/LQD_holdings.csv --govt ~/Downloads/GOVT_holdings.csv
python -m fimon.cli validate && python -m fimon.cli risk
```

Results are written to `reports/<date>/`: `validation_summary.json`, `validation_detail.csv` (with an explanation and a diagnostic note per bond), `fund_level_check.json`, `risk_report.json` and `bond_analytics.csv`. Validation runs the stale-price check only when an earlier snapshot exists.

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
- **Issuer grouping is approximate.** Movers and issuer-curve relative value group bonds by a cleaned-up holding name (iShares truncates names at 34 characters). Phase 2 adds a hand-checked issuer map.
- **Relative value has no ratings.** Sector flags mostly reflect credit quality; issuer-curve flags also catch structural differences (e.g. subordinated vs senior bank bonds) and low-coupon long bonds. Robust σ is floored at 5bp so quote noise isn't flagged. These are prompts to look, not trade signals.
- **One-day attribution includes pricing-time noise.** For bonds whose published analytics lag their price (see validation), day-over-day spread changes partly reflect when each day's price was struck.

---

## Roadmap

See [PLAN.md](PLAN.md) for the step-by-step build plan, and [ROADMAP.md](ROADMAP.md) for the summary: day-over-day P&L attribution, credit fundamentals from XBRL, LLM agents with tool calling, the claim verifier and its error-injection evaluation, and run-health monitoring.
