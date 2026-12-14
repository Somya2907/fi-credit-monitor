"""Command-line entry point.

    python -m fimon.cli fetch                      # download today's data into a dated snapshot
    python -m fimon.cli fetch --lqd ~/Downloads/LQD_holdings.csv --govt ~/Downloads/GOVT_holdings.csv
    python -m fimon.cli validate [--date YYYY-MM-DD]   # engine vs iShares-published analytics
    python -m fimon.cli fundcheck [--date YYYY-MM-DD]  # LQD-level duration/OAS vs published
    python -m fimon.cli risk     [--date YYYY-MM-DD]   # portfolio risk, scenarios, hedge
    python -m fimon.cli all                            # fetch + validate + risk
    python -m fimon.cli fetch --date 2026-12-10        # backfill a past business day

Outputs: data/snapshots/<date>/ (inputs, git-ignored) and reports/<date>/ (results).
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import pandas as pd

from .data import sources
from .engine.curve import TreasuryCurve
from .engine.risk import STANDARD_SCENARIOS, Portfolio
from .portfolio import DEFAULT_ALLOCATION, apply_call_adjustments, clean_holdings, model_portfolio
from .validate import compare, fund_level_check, summarize

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "data" / "snapshots"
REPORTS = ROOT / "reports"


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


def main():
    ap = argparse.ArgumentParser(prog="fimon")
    ap.add_argument("cmd", choices=["fetch", "validate", "fundcheck", "risk", "all"])
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--lqd", help="path to a manually downloaded LQD holdings CSV")
    ap.add_argument("--govt", help="path to a manually downloaded GOVT holdings CSV")
    a = ap.parse_args()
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


if __name__ == "__main__":
    main()
