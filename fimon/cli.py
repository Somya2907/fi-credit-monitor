"""Command-line entry point.

    python -m fimon.cli fetch                      # download today's data into a dated snapshot
    python -m fimon.cli fetch --lqd ~/Downloads/LQD_holdings.csv --govt ~/Downloads/GOVT_holdings.csv
    python -m fimon.cli validate [--date YYYY-MM-DD]   # engine vs iShares-published analytics
    python -m fimon.cli fundcheck [--date YYYY-MM-DD]  # LQD-level duration/OAS vs published
    python -m fimon.cli risk     [--date YYYY-MM-DD]   # portfolio risk, scenarios, hedge
    python -m fimon.cli changes [--from D0 --to D1]    # P&L attribution, movers, relative value
    python -m fimon.cli credit [--date D] [--top 40]    # issuer -> SEC mapping, fundamentals, watchlist
    python -m fimon.cli brief [--date D1] [--from D0]  # agents write reports/<D1>/brief.md (needs LLM_* in .env)
    python -m fimon.cli all                            # fetch + validate + fundcheck + risk + changes + credit
    python -m fimon.cli fetch --date 2026-12-10        # backfill a past business day

Outputs: data/snapshots/<date>/ (inputs, git-ignored) and reports/<date>/ (results).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .data import sources
from .engine.attribution import attribute
from .engine.movers import curve_change, top_spread_movers
from .engine.relval import relative_value
from .engine.curve import TreasuryCurve
from .engine.risk import STANDARD_SCENARIOS, Portfolio
from .monitoring import freshness, health, runlog
from .portfolio import DEFAULT_ALLOCATION, apply_call_adjustments, clean_holdings, model_portfolio
from .validate import compare, fund_level_check, summarize

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "data" / "snapshots"
REPORTS = ROOT / "reports"
RUNLOG = REPORTS / "runs.sqlite"           # run log (git-ignored with reports/)


# --------------------------------------------------------------------------- fetch
def fetch(lqd_path=None, govt_path=None, as_of_req: date | None = None) -> date:
    """Snapshot holdings + curve + FRED. as_of_req backfills a past business day
    from the iShares historical-holdings endpoint."""
    holdings, as_of = {}, None
    for fund, path in (("LQD", lqd_path), ("GOVT", govt_path)):
        d, df = sources.ishares_holdings(fund, path, as_of=None if path else as_of_req)
        holdings[fund], as_of = df, d or as_of
    as_of = as_of or date.today()
    out = SNAP / as_of.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    for fund, df in holdings.items():
        df.to_csv(out / f"holdings_{fund}.csv", index=False)

    curve_date, par = sources.treasury_curve_on(as_of)
    pd.Series(par, name="par_yield_pct").rename_axis("tenor_years").to_csv(out / "treasury_par.csv")
    try:
        sources.fred_oas().to_csv(out / "fred_oas.csv")
    except Exception as e:   # market context only; never blocks the run
        print(f"  ! FRED download failed ({e}); continuing without index spreads")
    try:   # fund-level analytics: latest only, usually dated one business day before holdings
        for fund in ("LQD",):
            fc = sources.ishares_fund_characteristics(fund)
            fc_day = fc["effective_duration"]["as_of"]
            (SNAP / fc_day).mkdir(parents=True, exist_ok=True)
            (SNAP / fc_day / f"fund_{fund}.json").write_text(json.dumps(fc, indent=1))
            print(f"  {fund} fund-level analytics as of {fc_day} saved")
    except Exception as e:
        print(f"  ! fund page download failed ({e}); fund-level check skipped")
    meta = {"holdings_as_of": as_of.isoformat(), "curve_date": curve_date.isoformat(),
            "n_LQD": len(holdings["LQD"]), "n_GOVT": len(holdings["GOVT"]),
            "holdings_source": "manual file" if lqd_path or govt_path
            else ("historical endpoint" if as_of_req else "latest-holdings.csv")}
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    print(f"Snapshot saved: {out}  {meta}")
    if curve_date != as_of:
        print(f"  ! Treasury curve is from {curve_date}, holdings from {as_of}")
    return as_of


# --------------------------------------------------------------------------- load
def latest_snapshot() -> date:
    days = sorted(p.name for p in SNAP.iterdir() if p.is_dir()) if SNAP.exists() else []
    if not days:
        raise SystemExit("No snapshots yet. Run: python -m fimon.cli fetch")
    return date.fromisoformat(days[-1])


def load_snapshot(day: date):
    d = SNAP / day.isoformat()
    holdings = {}
    for fund in ("LQD", "GOVT"):
        df = pd.read_csv(d / f"holdings_{fund}.csv", dtype={"cusip": str})
        for c in ("maturity", "accrual"):
            if c in df:
                df[c] = pd.to_datetime(df[c], errors="coerce").dt.date
        holdings[fund] = clean_holdings(df, fund)
    par = pd.read_csv(d / "treasury_par.csv").set_index("tenor_years").par_yield_pct.to_dict()
    return holdings, TreasuryCurve(day, par)


# --------------------------------------------------------------------------- validate
def previous_snapshot(day: date) -> date | None:
    days = sorted(p.name for p in SNAP.iterdir() if p.is_dir() and p.name < day.isoformat())
    return date.fromisoformat(days[-1]) if days else None


def run_validate(day: date) -> tuple[pd.DataFrame, dict]:
    holdings, _ = load_snapshot(day)
    prev = previous_snapshot(day)
    prev_h = pd.concat(load_snapshot(prev)[0].values()) if prev else None
    cmp = compare(pd.concat(holdings.values()), day, prev_h)
    summ = summarize(cmp)
    summ["prior_snapshot_for_stale_check"] = prev.isoformat() if prev else None
    out = REPORTS / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    cmp.to_csv(out / "validation_detail.csv", index=False)
    (out / "validation_summary.json").write_text(json.dumps(summ, indent=1))
    print("Validation vs iShares:", json.dumps(summ, indent=1))
    return cmp, summ


# --------------------------------------------------------------------------- fund-level check
def fund_check_days() -> list[date]:
    """Snapshots that have both holdings and same-dated published fund analytics."""
    return [date.fromisoformat(p.parent.name) for p in sorted(SNAP.glob("*/fund_LQD.json"))
            if (p.parent / "holdings_LQD.csv").exists()]


def run_fund_check(day: date | None = None) -> dict | None:
    days = fund_check_days()
    day = day or (days[-1] if days else None)
    if day is None or day not in days:
        print("Fund-level check: no snapshot with both holdings and fund analytics for that date")
        return None
    d = SNAP / day.isoformat()
    raw = pd.read_csv(d / "holdings_LQD.csv", dtype={"cusip": str})
    for c in ("maturity", "accrual"):
        raw[c] = pd.to_datetime(raw[c], errors="coerce").dt.date
    _, curve = load_snapshot(day)
    res = fund_level_check(raw, curve, day, json.loads((d / "fund_LQD.json").read_text()))
    out = REPORTS / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    (out / "fund_level_check.json").write_text(json.dumps(res, indent=1))
    e, s = res["effective_duration"], res["spread_bp"]
    print(f"\nLQD fund-level check {day}: duration ours {e['ours_bullet_mod_duration']} (bullet) -> "
          f"{e['reconstructed_fund_effective_duration']} reconstructed vs {e['published']} published "
          f"(residual {e['bridge']['residual']:+.3f})")
    print(f"  spread: z (call-adj) {s['ours_z_spread_call_adjusted']}bp vs OAS {s['published_oas']}bp "
          f"(gap {s['gap_z_call_adjusted_vs_oas']:+.1f}bp)")
    return res


# --------------------------------------------------------------------------- risk
def run_risk(day: date, allocation=DEFAULT_ALLOCATION) -> dict:
    holdings, curve = load_snapshot(day)
    cmp = compare(pd.concat(holdings.values()), day)
    specs = apply_call_adjustments(model_portfolio(holdings, allocation), cmp)
    port = Portfolio(day, specs, curve)
    krd = port.key_rate_dv01()
    report = {
        "summary": port.summary(),
        "allocation": allocation,
        "dv01_full_revaluation": port.parallel_dv01_full_reval(),
        "key_rate_dv01": {str(k): float(v) for k, v in krd.sum().items()},
        "scenarios": [port.run_scenario(s) for s in STANDARD_SCENARIOS],
        "hedge": port.hedge(krd),
        "corp_g_spread_by_sector_bp": port.bonds[port.bonds.asset_type == "corporate"]
        .groupby("sector").g_spread_bp.mean().round(1).sort_values().to_dict(),
    }
    out = REPORTS / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    port.bonds.to_csv(out / "bond_analytics.csv", index=False)
    (out / "risk_report.json").write_text(json.dumps(report, indent=1, default=str))
    s = report["summary"]
    print(f"\nPortfolio {day}: MV ${s['market_value']/1e6:,.0f}mm | yield {s['yield_pct']:.2f}% | "
          f"mod dur {s['mod_duration']:.2f} | DV01 ${s['dv01']:,.0f} | CS01 ${s['cs01']:,.0f}")
    for r in report["scenarios"]:
        print(f"  {r['scenario']:16s} {r['pnl']/1e6:+8.2f}mm  ({r['pnl_pct']:+.2f}%)")
    print("  Bucket hedge (short face):",
          {k: f"${v/1e6:,.0f}mm" for k, v in report["hedge"]["bucket_hedge_short_face"].items()})
    return report


# --------------------------------------------------------------------------- changes
def validation_for(day: date, holdings: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Cached validation_detail.csv for the day if present, else recompute (no file written)."""
    p = REPORTS / day.isoformat() / "validation_detail.csv"
    if p.exists():
        return pd.read_csv(p, dtype={"cusip": str})
    return compare(pd.concat(holdings.values()), day)


def pricing_flagged(*validations: pd.DataFrame) -> set[str]:
    """CUSIPs whose published analytics showed a pricing-time issue (stale price, or a
    diagnostic note) in any of the given validation tables."""
    flagged = set()
    for v in validations:
        note = v["note"].notna() if "note" in v else False
        flagged |= set(v.loc[v.explanation.str.contains("stale", na=False) | note, "cusip"])
    return flagged


def snapshot_meta(*days: date) -> dict:
    return {d.isoformat(): json.loads((SNAP / d.isoformat() / "meta.json").read_text())
            for d in days if (SNAP / d.isoformat() / "meta.json").exists()}


def _bond_rows(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    return [{k: (round(float(v), 2) if isinstance(v, (float, int)) and k != "id" else v)
             for k, v in r.items()} for r in df[cols].to_dict("records")]


def run_changes(d0: date, d1: date, allocation=DEFAULT_ALLOCATION, n: int = 10) -> dict:
    """What changed between two snapshots, and why: P&L attribution, curve change,
    spread movers and relative value. Writes reports/<d1>/changes.json and CSVs."""
    if d0 >= d1:
        raise SystemExit(f"--from ({d0}) must be before --to ({d1})")
    (h0, c0), (h1, c1) = load_snapshot(d0), load_snapshot(d1)
    v0, v1 = validation_for(d0, h0), validation_for(d1, h1)
    specs0 = apply_call_adjustments(model_portfolio(h0, allocation), v0)
    specs1 = apply_call_adjustments(model_portfolio(h1, allocation), v1)

    att = attribute(d0, specs0, c0.par, d1, specs1, c1.par)
    att.bonds["data_flag"] = np.where(att.bonds.id.isin(pricing_flagged(v0, v1)),
                                      "pricing-time (see validation)", None)
    b = att.bonds[att.bonds.error.isna()]
    port1 = Portfolio(d1, specs1, c1)
    unexplained = set(v1.loc[v1.explanation == "unexplained", "cusip"])
    rv = relative_value(port1.bonds[port1.bonds.error.isna()], exclude_ids=unexplained)
    rv_iss = relative_value(port1.bonds[port1.bonds.error.isna()], exclude_ids=unexplained, by="issuer")

    meta = snapshot_meta(d0, d1)
    warnings = [f"{d}: curve dated {m['curve_date']}, holdings {m['holdings_as_of']}"
                for d, m in meta.items() if m.get("curve_date") != m.get("holdings_as_of")]
    comp = ["total", *att.COMPONENTS]
    cols = ["id", "name", "sector", "mv0", *comp, "dz_bp", "dz_ex_basis_bp", "data_flag"]
    report = {
        "from": d0.isoformat(), "to": d1.isoformat(), "allocation": allocation,
        "data": meta, "freshness_warnings": warnings,
        "method": "full revaluation; positions fixed at day-0 face; T+1 settlement; "
                  "see fimon/engine/attribution.py for component definitions",
        "portfolio": att.totals(),
        "by_asset_type": att.totals("asset_type"),
        "by_sector": att.totals("sector"),
        "reconciliation": att.reconciliation(),
        "treasury_basis_bp": att.basis_curve,
        "added": {"n": len(att.added), "market_value": float(att.added.market_value.sum()),
                  "bonds": _bond_rows(att.added, ["id", "name", "sector", "coupon", "market_value"])},
        "removed": {"n": len(att.removed), "market_value": float(att.removed.market_value.sum()),
                    "bonds": _bond_rows(att.removed, ["id", "name", "sector", "coupon", "market_value"])},
        "top_contributors": {"gainers": _bond_rows(b.nlargest(n, "total"), cols),
                             "losers": _bond_rows(b.nsmallest(n, "total"), cols)},
        "curve_change": curve_change(c0.par, c1.par),
        "spread_movers": {"issuer": top_spread_movers(b, n, "issuer"),
                          "sector": top_spread_movers(b, n, "sector")},
        "corp_spread_change_bp": {
            "raw_vs_cmt_mv_weighted": float(np.average(b[b.asset_type == "corporate"].dz_bp,
                                                       weights=b[b.asset_type == "corporate"].mv0)),
            "ex_treasury_basis_mv_weighted": float(np.average(b[b.asset_type == "corporate"].dz_ex_basis_bp,
                                                              weights=b[b.asset_type == "corporate"].mv0))},
        "relative_value": {
            g: {"as_of": d1.isoformat(), "peer_group": g, "n_bonds": int(len(df)),
                "n_excluded_unexplained": len(unexplained),
                "n_cheap": int((df.flag == "cheap").sum()), "n_rich": int((df.flag == "rich").sum()),
                "caveat": caveat,
                "cheapest": _bond_rows(df.nlargest(n, "z"), list(df.columns)),
                "richest": _bond_rows(df.nsmallest(n, "z"), list(df.columns))}
            for g, df, caveat in (
                ("sector", rv, "no ratings in the data: sector flags largely reflect credit quality"),
                ("issuer", rv_iss, "vs the same issuer's other bonds: credit quality held fixed"))},
    }
    out = REPORTS / d1.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    att.bonds.to_csv(out / "attribution.csv", index=False)
    pd.concat([rv, rv_iss]).to_csv(out / "relative_value.csv", index=False)
    (out / "changes.json").write_text(json.dumps(report, indent=1, default=str))

    p = report["portfolio"]
    print(f"\nChanges {d0} -> {d1} ({p['n_bonds']} bonds held both days)")
    print("  P&L $mm: " + " | ".join(f"{k} {p[k]/1e6:+.3f}" for k in comp)
          + f"   (max |residual| per bond ${report['reconciliation']['max_abs_residual_usd']:.4f})")
    cc = report["curve_change"]
    print("  Curve bp: " + " ".join(f"{t} {v:+.0f}" for t, v in cc["tenor_change_bp"].items()
                                     if t in ("2Y", "5Y", "10Y", "30Y"))
          + f" | 2s10s {cc['2s10s']['change_bp']:+.0f} | 5s30s {cc['5s30s']['change_bp']:+.0f}")
    cs = report["corp_spread_change_bp"]
    print(f"  Corp spreads: {cs['ex_treasury_basis_mv_weighted']:+.1f}bp net of Treasury basis "
          f"({cs['raw_vs_cmt_mv_weighted']:+.1f}bp vs CMT)")
    rvs = report["relative_value"]
    print(f"  Added {report['added']['n']}, removed {report['removed']['n']} | RV vs sector: "
          f"{rvs['sector']['n_cheap']} cheap / {rvs['sector']['n_rich']} rich; vs issuer curve: "
          f"{rvs['issuer']['n_cheap']} cheap / {rvs['issuer']['n_rich']} rich")
    for w in warnings:
        print(f"  ! {w}")
    return report


# --------------------------------------------------------------------------- credit
def _str_or_none(v):
    return v if isinstance(v, str) and v else None


def run_credit(day: date, top_n: int = 40) -> dict:
    """Map LQD issuers to SEC filers, then fundamentals and watchlist flags for the
    top_n issuers by weight. Writes reports/<day>/credit.json and issuer_map.csv."""
    from .credit.fundamentals import credit_flags, issuer_fundamentals
    from .credit.issuers import coverage, issuer_table, map_issuers
    from .engine.movers import issuer_key

    lqd = pd.read_csv(SNAP / day.isoformat() / "holdings_LQD.csv", dtype={"cusip": str})
    mapped = map_issuers(issuer_table(lqd), sources.sec_company_tickers())
    spreads = {}
    ba = REPORTS / day.isoformat() / "bond_analytics.csv"
    if ba.exists():   # issuer spread context from the risk run (MV-weighted z-spread)
        b = pd.read_csv(ba)
        b = b[(b.asset_type == "corporate") & b.error.isna()].assign(issuer=lambda d: d.name.map(issuer_key))
        spreads = b.groupby("issuer").apply(
            lambda g: float(np.average(g.z_spread_bp, weights=g.market_value)), include_groups=False).to_dict()

    issuers = []
    for r in mapped.head(top_n).itertuples():
        rec = {"issuer": r.issuer, "weight_pct": float(r.weight_pct), "n_bonds": int(r.n_bonds),
               "sector": r.sector, "z_spread_bp": spreads.get(r.issuer),
               "cik": None if pd.isna(r.cik) else int(r.cik), "ticker": _str_or_none(r.ticker),
               "sec_title": _str_or_none(r.sec_title), "mapping": r.method,
               "relationship": _str_or_none(r.relationship), "financial": bool(r.financial),
               "note": _str_or_none(r.note)}
        if pd.isna(r.cik):
            rec |= {"fundamentals": {"status": "not available: issuer not mapped to an SEC filer"},
                    "flags": {"watchlist": None, "reasons": [], "status": "not available: unmapped"}}
        elif r.financial:
            rec |= {"fundamentals": {"status": "not computed: financial issuer"},
                    "flags": credit_flags({}, financial=True)}
        else:
            try:
                f = issuer_fundamentals(sources.sec_company_facts(int(r.cik)))
            except Exception as e:      # network / SEC errors: report, never guess
                f = {"status": f"not available: download failed ({e})"}
            rec |= {"fundamentals": f, "flags": credit_flags(f, financial=False)}
        issuers.append(rec)

    nonfin = [i for i in issuers if not i["financial"]]
    report = {
        "as_of": day.isoformat(), "top_n": top_n, "mapping_coverage": coverage(mapped, top_n),
        "rules": {"watchlist": "debt/EBITDA > 4x, or EBIT/interest < 3x, or debt/EBITDA up > 1x YoY",
                  "financials": "banks, brokers and finance companies are excluded from leverage "
                                "ratios: debt funds their balance sheet, so EBITDA-based ratios "
                                "are not meaningful"},
        "summary": {
            "n_non_financial": len(nonfin),
            "n_fundamentals_ok": sum(i["fundamentals"].get("status") == "ok" for i in nonfin),
            "top20_non_financial_ok": sum(i["fundamentals"].get("status") == "ok" for i in nonfin[:20]),
            "watchlist": [i["issuer"] for i in issuers if i["flags"]["watchlist"]],
            "not_available": {i["issuer"]: i["fundamentals"].get("status") for i in nonfin
                              if i["fundamentals"].get("status") != "ok"},
        },
        "issuers": issuers,
    }
    out = REPORTS / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    mapped.to_csv(out / "issuer_map.csv", index=False)
    (out / "credit.json").write_text(json.dumps(report, indent=1, default=str, allow_nan=False))

    c, s = report["mapping_coverage"], report["summary"]
    print(f"\nCredit {day}: {c['n_issuers']} LQD issuers, {c['weight_pct_mapped']}% of weight mapped "
          f"({c['weight_pct_by_method']})")
    print(f"  Top {top_n}: {s['n_non_financial']} non-financial, fundamentals ok for "
          f"{s['n_fundamentals_ok']} (top 20: {s['top20_non_financial_ok']}/20)")
    for i in issuers:
        if i["flags"]["watchlist"]:
            m = i["fundamentals"]["metrics"]
            lev, cov = m["debt_to_ebitda"]["value"], m["interest_coverage"]["value"]
            fmt = lambda v: f"{v:.2f}x" if isinstance(v, float) else str(v)
            proxy = " (proxy)" if m["interest_expense"].get("basis", "").startswith("cash interest paid") else ""
            print(f"  WATCH {i['issuer'][:32]:32s} debt/EBITDA {fmt(lev):>14s} | coverage "
                  f"{fmt(cov) + proxy:>14s} | "
                  + "; ".join(r["rule"] for r in i["flags"]["reasons"]))
    for k, v in s["not_available"].items():
        print(f"  n/a   {k:32s} {v}")
    return report


# --------------------------------------------------------------------------- brief
def run_brief(day: date, prev: date | None = None, model=None, verifier_model=None) -> dict:
    """Agents write the daily brief from tool outputs only. Writes reports/<day>/:
    brief.md (if it passes verification) or brief_blocked.md, ledger.jsonl and brief_run.json."""
    from .agents.graph import generate_brief
    from .agents.ledger import EvidenceLedger, RunGuard
    from .agents.llm import LLMConfig, configure_tracing, make_chat_model
    from .agents.state import load_state
    from .agents.tools import Toolbox

    cfg = LLMConfig.from_env()            # fails fast on missing model, key or prices
    vcfg = LLMConfig.verifier_from_env()  # None: the writer's model verifies its own draft
    configure_tracing()
    model = model or make_chat_model(cfg)
    if vcfg is not None:
        verifier_model = verifier_model or make_chat_model(vcfg)
    print(f"Brief {day}: building engine state ...")
    t0 = time.monotonic()
    state = load_state(day, prev)
    build_s = time.monotonic() - t0
    ledger = EvidenceLedger()
    guard = RunGuard(cfg.price_in_per_mtok, cfg.price_out_per_mtok, cost_cap_usd=cfg.cost_cap_usd,
                     cache_read_multiplier=cfg.cache_read_multiplier,
                     cache_write_multiplier=cfg.cache_write_multiplier)
    warnings = freshness.check(state.data, state.as_of, state.prev, date.today(),
                               credit_available=state.credit is not None)
    for w in warnings:
        print(f"  data check: {w}")
    trace = {"run_id": ledger.run_id, "as_of": state.as_of.isoformat(), "prev": state.prev.isoformat(),
             "model": cfg.model, "verifier_model": vcfg.model if vcfg else cfg.model}
    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    res = generate_brief(model, Toolbox(state, ledger, guard), guard, state.as_of, state.prev,
                         prompt_caching=cfg.prompt_caching, verifier_model=verifier_model, verifier_pricing=vcfg,
                         trace=trace)

    out = REPORTS / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    ledger.save(out / "ledger.jsonl")
    run = {"run_id": ledger.run_id, "date": day.isoformat(), "prev": state.prev.isoformat(),
           "model": cfg.model, "verifier_model": vcfg.model if vcfg else cfg.model,
           "engine_state_build_s": round(build_s, 1), "run_at": run_at,
           "tracing": {"enabled": os.environ.get("LANGSMITH_TRACING", "").lower() == "true",
                       "project": os.environ.get("LANGSMITH_PROJECT")},
           "data_check": {"as_of": _data_as_of(state), "warnings": warnings}, **res}
    (out / "brief_run.json").write_text(json.dumps(run, indent=1, default=str))
    with runlog.connect(RUNLOG) as con:
        runlog.record(con, run, source=str(out))
    for stale in ("brief.md", "brief_blocked.md", "summary.pptx"):     # the slide belongs to a published brief
        (out / stale).unlink(missing_ok=True)
    if res["draft"]:
        name = "brief.md" if res["status"] == "published" else "brief_blocked.md"
        (out / name).write_text(render_brief(state, ledger, run))
    if res["status"] == "published":
        run_slide(day, state.prev, state)
    g = res["guard"]
    print(f"  status: {res['status']} | {g['n_tool_calls']} tool calls, {res['n_evidence']} evidence entries | "
          f"{g['tokens_in']:,} in ({g['cache_read']:,} cached reads) / "
          f"{g['tokens_out']:,} out tokens, ${g['cost_usd']:.4f} | "
          f"{res['latency_s']:.0f}s | revisions {res['revisions']}")
    for e in g["events"]:
        print(f"  ! {e}")
    for f in res["failures"]:
        print(f"  x {f['problem']}: {f['sentence'][:100]}")
    return run


def _data_as_of(state) -> str:
    meta = state.data.get(state.as_of.isoformat(), {})
    return meta.get("holdings_as_of") or state.as_of.isoformat()


def _evidence_line(e: dict) -> str:
    """One line of the brief's evidence index: the call, then where its numbers come from."""
    if e["tool"] == "calc":
        call = f"`calc: {e['args'].get('expression')}` ({e['args'].get('label')})"
    else:
        call = f"`{e['tool']}({', '.join(f'{k}={v!r}' for k, v in e['args'].items())})`"
    src = "; ".join(x for x in (e.get("source"), e.get("as_of") and f"as of {e['as_of']}") if x)
    return f"- **{e['id']}** {call}" + (f": {src}" if src else "")


def render_brief(state, ledger, res) -> str:
    """The writer's draft plus a header, data check, evidence index and run-health footer
    (all written by code, not the LLM)."""
    alloc = " + ".join(f"${v / 1e6:,.0f}mm {k}" for k, v in state.allocation.items())
    head = [f"# Daily portfolio brief: {state.as_of}", "",
            f"*Model portfolio of real iShares holdings ({alloc}); changes since {state.prev}. "
            f"Every number cites an evidence entry [E#]: a tool output recorded in `ledger.jsonl` "
            f"(run {ledger.run_id}).*", ""]
    warnings = res.get("data_check", {}).get("warnings", [])
    if warnings:
        head += ["> **Data check:** " + "; ".join(w[0].upper() + w[1:] for w in warnings) + ".", ""]
    if res["status"] != "published":
        reason = res.get("stop_reason")
        head += [f"> **Not published ({res['status']}).**"
                 + (f" {reason[0].upper()}{reason[1:]}." if reason else ""), ""]
    ev = ["", "---", "", "## Evidence", ""]
    ev += [_evidence_line(e) for e in ledger.entries]
    verified = sum(claim["status"] == "verified" for claim in res.get("claims", []))
    ev += ["", f"Verification: {verified}/{len(res.get('claims', []))} claims verified; "
               f"{res['revisions']} revision(s); status {res['status']}."]
    if res["status"] != "published":
        ev += ["", "Failed checks:"] + [f"- {f['problem']}: \"{f['sentence']}\"" for f in res["failures"]]
    ev += ["", f"*{health.footer(res, res.get('data_check', {}).get('as_of') or state.as_of, warnings)}*"]
    return "\n".join(head) + "\n" + res["draft"].strip() + "\n" + "\n".join(ev) + "\n"


def run_slide(day: date, prev: date | None = None, state=None) -> Path:
    """One-slide summary: numbers from the engine tools, takeaways from the published brief
    (if any). Writes reports/<day>/summary.pptx. No LLM calls."""
    from .agents.state import load_state
    from .report import slide

    state = state or load_state(day, prev)
    out = REPORTS / day.isoformat()
    run_file, brief_file = out / "brief_run.json", out / "brief.md"
    run = json.loads(run_file.read_text()) if run_file.exists() else None
    brief = brief_file.read_text() if brief_file.exists() else None
    footer = health.footer(run, run.get("data_check", {}).get("as_of") or day,
                           run.get("data_check", {}).get("warnings", [])) if run else ""
    path = slide.build(slide.slide_data(state, brief, run, footer), out / "summary.pptx")
    print(f"Slide: {path.relative_to(ROOT)}" + ("" if run else " (no brief run yet: no takeaways)"))
    return path


def run_runlog() -> dict:
    """Log any brief_run.json not logged yet (reports/<date>/ and reports/evals/runs/), then print
    the run log and its summary: publish rate, cost and latency p50/p95, failures, verifier pass rate."""
    files = [*REPORTS.glob("*/brief_run.json"), *REPORTS.glob("evals/runs/*/brief_run.json")]
    with runlog.connect(RUNLOG) as con:
        added = runlog.import_runs(con, files)
        print(f"Run log {RUNLOG.relative_to(ROOT)}: {added} run(s) added\n")
        print(runlog.table(con))
        stats = runlog.summary(con)
    print("\n" + "  ".join(f"{k}={v}" for k, v in stats.items()))
    return stats


def run_serve(port: int = 8000) -> None:
    """Local read-only dashboard over reports/ at http://127.0.0.1:<port>/ (localhost only: the
    reports contain iShares data, which is for personal, non-commercial use)."""
    from .web.server import make_server
    files = [*REPORTS.glob("*/brief_run.json"), *REPORTS.glob("evals/runs/*/brief_run.json")]
    if files:
        with runlog.connect(RUNLOG) as con:
            runlog.import_runs(con, files)
    srv = make_server(REPORTS, RUNLOG, port)
    print(f"Dashboard: http://127.0.0.1:{srv.server_address[1]}/  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def main():
    ap = argparse.ArgumentParser(prog="fimon")
    ap.add_argument("cmd", choices=["fetch", "validate", "fundcheck", "risk", "changes", "credit", "brief", "slide",
                                    "runlog", "serve", "all"])
    ap.add_argument("--top", type=int, default=40, help="credit: number of issuers by weight")
    ap.add_argument("--port", type=int, default=8000, help="serve: dashboard port")
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--from", dest="d_from", type=date.fromisoformat, help="changes: start snapshot")
    ap.add_argument("--to", dest="d_to", type=date.fromisoformat, help="changes: end snapshot")
    ap.add_argument("--lqd", help="path to a manually downloaded LQD holdings CSV")
    ap.add_argument("--govt", help="path to a manually downloaded GOVT holdings CSV")
    a = ap.parse_args()
    if a.cmd == "changes":
        d1 = a.d_to or latest_snapshot()
        d0 = a.d_from or previous_snapshot(d1)
        if d0 is None:
            raise SystemExit(f"No snapshot before {d1}. Backfill one: python -m fimon.cli fetch --date ...")
        run_changes(d0, d1)
        return
    if a.cmd == "credit":
        run_credit(a.date or latest_snapshot(), a.top)
        return
    if a.cmd == "slide":
        run_slide(a.date or latest_snapshot(), a.d_from)
        return
    if a.cmd == "runlog":
        run_runlog()
        return
    if a.cmd == "serve":
        run_serve(a.port)
        return
    if a.cmd == "brief":
        run_brief(a.date or latest_snapshot(), a.d_from)
        return
    if a.cmd in ("fetch", "all"):
        day = fetch(a.lqd, a.govt, a.date)
    else:
        day = a.date or latest_snapshot()
    if a.cmd in ("validate", "all"):
        run_validate(day)
    if a.cmd == "fundcheck":
        run_fund_check(a.date)
    if a.cmd == "all":
        run_fund_check()          # latest date with same-dated fund analytics
    if a.cmd in ("risk", "all"):
        run_risk(day)
    if a.cmd == "all" and previous_snapshot(day):
        run_changes(previous_snapshot(day), day)
    if a.cmd == "all":
        run_credit(day, a.top)    # SEC data cached 7 days: fundamentals change quarterly


if __name__ == "__main__":
    main()
