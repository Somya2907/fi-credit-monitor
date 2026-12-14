# Roadmap

## Done (Day 1)
- [x] Real-data loaders: Treasury par curve, iShares LQD/GOVT holdings, FRED ICE BofA OAS, SEC XBRL
- [x] QuantLib engine: yield, duration, convexity, DV01, G/z-spread, CS01, key-rate DV01
- [x] Full-revaluation scenarios and a 2/5/10/30y bucket hedge
- [x] Bond-by-bond validation against iShares, with a tested explanation for each mismatch
- [x] CLI: `fetch | validate | risk | all`; 11 unit tests
- [x] Full-universe run (3,442 bonds), T+0 settlement fix, stale-price and long-first-coupon rules, LQD fund-level check, backfilled second snapshot; 20 tests
- [x] Day-over-day P&L attribution (roll / curve / Treasury basis / spread / residual), spread movers, curve change, relative value vs sector and issuer curve, `changes` CLI; curve day-count fix; 41 tests
- [x] Credit fundamentals: LQD issuer → SEC CIK mapping (hand-checked top 40), 10-K XBRL leverage/coverage with provenance on every number, watchlist flags, `credit` CLI; 58 tests
- [x] Agent layer with tool calls, an evidence ledger, a LangGraph monitor and writer, citation verification and a `brief` CLI. The December 11 brief published on Bedrock with cache reads in the monitor and revision.
- [x] Claim verifier with literal anchors, structured extraction, field and unit checks, entity and direction checks, and causal entailment. Offline tests cover each failure type and block a brief after unsuccessful revisions. Live (Opus 4.6 writer, Sonnet 4.6 verifier): published 2026-12-11 brief, 107/107 claims verified, $0.42, after eight runs that found and fixed verifier false alarms and one false negative. It catches the writer's recurring false range claim. A verified brief needs a cap of about $0.45, not $0.25.

## Day 2: what changed, why, and can we trust the AI's explanation?

### 1. Day-over-day P&L attribution  `fimon/engine/attribution.py`
Uses two consecutive snapshots. Splits each bond's price change into **curve move + spread move + carry/roll + residual**, and reports the residual as a reconciliation check (target: under 5% of the total move).

### 2. Credit fundamentals  `fimon/credit/fundamentals.py`
For the issuers behind the biggest spread movers: debt/EBITDA, interest coverage and net debt from XBRL, using the tag fallbacks in `sources.XBRL_TAGS`. When no tag exists, report "not available" instead of estimating.

### 3. Agents (LangGraph)  `fimon/agents/`
Agent tools: `get_portfolio_summary`, `get_pnl_attribution`, `top_spread_movers`, `run_scenario`, `get_hedge`, `get_relative_value`, `get_issuer_fundamentals`, `search_filing`.
- **Monitor agent** decides what matters today.
- **Writer agent** drafts the one-page brief and a one-slide summary.
- **Verifier** checks each draft against cited ledger outputs. It logs each claim's verdict and reason and sends failures back to the writer. Drafts with unresolved failures are blocked.

### 4. Evaluation  `evals/`
- Engine: validation vs iShares on the full universe (above)
- [x] Tool use: 24-question gold set. Right tool 24/24, right arguments 24/24 (23/24 before a scorer fix), answers 21/21 scored + 3 checked by hand
- [x] Verifier: error injection across 5 types. 92% caught on a held-out seed (70/76); 0.2% false alarms on clean drafts after fixes (not held out)
- [x] LLM judge vs 50 claims labelled by Claude and Codex (not a human): 92% agreement, κ 0.84, all misses lenient
- [x] Writer first-draft error rate: 1.8 material errors per 100 claims; 1 material error published in 3 Phase 4 briefs

### 5. Run health  (LangSmith tracing + SQLite run log)
Records cost, tokens, latency (p50/p95), tool calls, loop guard (`recursion_limit`, max 12 tool calls, repeated-call stop), failures and the verifier pass rate. Every brief ends with a run-health footer.
- [x] SQLite run log with p50/p95 cost and latency (`python -m fimon.cli runlog`), run-health footer, data-freshness check in the brief header
- [x] One-slide summary (`summary.pptx`): numbers from tools, takeaways from verified brief bullets
- [x] LangSmith traces: wired with run metadata; key added 2026-12-14 and traces sent (to be confirmed in the LangSmith UI)
