"""Day-over-day P&L attribution by full revaluation.

For every bond held on both days, with the position size fixed at day 0:

    V0       actual day-0 dirty value (published clean price + accrued)
    V0_model day-0 value repriced on the day-0 curve at the day-0 z-spread
    V_roll   value at the day-1 date on an UNCHANGED curve (same par yield at
             each tenor) at the day-0 z-spread: carry and roll-down
    V_curve  value at the day-1 date on the day-1 curve at the day-0 z-spread
    V_basis  as V_curve, with the z-spread moved by the Treasury basis change b(t)
    V1       actual day-1 dirty value (published clean price + accrued)
    C        coupons paid between the two settlement dates

    roll     = V_roll + C - V0_model
    curve    = V_curve - V_roll       (move in the CMT par curve)
    basis    = V_basis - V_curve      (move in actual Treasury prices vs CMT)
    spread   = V1 - V_basis           (for corporates: the credit-spread move)
    total    = V1 + C - V0            (the actual change, coupons included)
    residual = total - (roll + curve + basis + spread) = V0_model - V0

The residual is how well the day-0 z-spread reprices the day-0 price; it should
be cents, and it is the reconciliation check.

Why a basis term: the CMT curve (Treasury's mid-afternoon bid-side curve) and the
bond prices in the holdings files are struck at different times and sources. On
11 Dec 2026 GOVT bond yields fell 1-3bp less than CMT at every maturity. Without
this term that gap would land in "curve" for Treasuries and inflate every corporate
spread change. b(t) is the median z-spread change of the Treasuries held, by
maturity bucket, linearly interpolated (flat beyond the end buckets).

Settlement is T+1 (street convention), as in the risk engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd
import QuantLib as ql

from .bonds import BondSpec, analyze, build_bond, day_counter
from .curve import TreasuryCurve, price_with_spread, z_spread


@dataclass
class Attribution:
    bonds: pd.DataFrame      # one row per bond held on both days
    added: pd.DataFrame      # held on day 1 only (valued at day 1)
    removed: pd.DataFrame    # held on day 0 only (valued at day 0)

    COMPONENTS = ("roll", "curve", "basis", "spread", "residual")
    basis_curve: dict | None = None   # {bucket mid-maturity (y): Treasury basis change (bp)}

    def totals(self, by: str | None = None) -> dict:
        ok = self.bonds[self.bonds.error.isna()]
        cols = ["mv0", "total", *self.COMPONENTS]
        if by is None:
            return {c: float(ok[c].sum()) for c in cols} | {"n_bonds": int(len(ok))}
        g = ok.groupby(by)[cols].sum()
        return {k: {c: float(v) for c, v in row.items()} for k, row in g.iterrows()}

    def reconciliation(self, tol_usd: float = 1.0) -> dict:
        ok = self.bonds[self.bonds.error.isna()]
        r = ok.residual.abs()
        return {"max_abs_residual_usd": float(r.max()) if len(r) else 0.0,
                "sum_residual_usd": float(ok.residual.sum()),
                "n_bonds_residual_over_tol": int((r > tol_usd).sum()), "tol_usd": tol_usd,
                "n_errors": int(self.bonds.error.notna().sum())}


def _coupons_between(bond: ql.Bond, d0: ql.Date, d1: ql.Date) -> float:
    """Cash flows (per 100) paid after settlement d0, up to and including settlement d1."""
    return sum(cf.amount() for cf in bond.cashflows() if d0 < cf.date() <= d1)


BASIS_BUCKETS_Y = [0, 1, 2, 3, 5, 7, 10, 20, 100]


def treasury_basis_curve(t_years, dz_bp) -> dict[float, float]:
    """Median z-spread change (bp) of Treasuries by maturity bucket, keyed by the
    bucket's median maturity. Empty buckets are skipped."""
    df = pd.DataFrame({"t": t_years, "dz": dz_bp}).dropna()
    df["b"] = pd.cut(df.t, BASIS_BUCKETS_Y)
    g = df.groupby("b", observed=True).agg(t=("t", "median"), dz=("dz", "median"))
    return {round(float(r.t), 3): float(r.dz) for r in g.itertuples()}


def _basis_at(curve: dict[float, float] | None, t: float) -> float:
    if not curve:
        return 0.0
    ts = sorted(curve)
    return float(np.interp(t, ts, [curve[k] for k in ts]))


def attribute(day0: date, specs0: list[BondSpec], par0: dict[float, float],
              day1: date, specs1: list[BondSpec], par1: dict[float, float],
              treasury_basis: bool = True) -> Attribution:
    """P&L attribution between two snapshots.

    specs0 / specs1: the portfolio on each day (BondSpec carries the published clean
    price and the position's face). For bonds held both days, day-0 terms and face
    are used with the day-1 price. par0 / par1: Treasury par curves {tenor_y: %}.
    treasury_basis: estimate b(t) from the Treasuries held (else b = 0)."""
    px1 = {s.id: s.clean_price for s in specs1}
    both = [s for s in specs0 if s.id in px1]
    ids0 = {s.id for s in specs0}

    # ---- day 0: actual value, z-spread, model value ------------------------
    c0 = TreasuryCurve(day0, par0)
    state, rows = {}, {}
    for s in both:
        try:
            b, dc = build_bond(s, day0), day_counter(s.asset_type)   # evaluation date = day0
            dirty0 = s.clean_price + ql.BondFunctions.accruedAmount(b)
            z0 = z_spread(b, s.clean_price, c0, dc)
            state[s.id] = (b, dc, z0, b.settlementDate())
            rows[s.id] = {"dirty0": dirty0, "v0_model": price_with_spread(b, c0, z0, dc), "z0_bp": z0 * 1e4}
        except Exception as e:                       # keep a record; never drop silently
            rows[s.id] = {"error": f"day0: {e}"}

    # ---- day 1: unchanged curve (roll), then the day-1 curve ---------------
    c_roll = TreasuryCurve(day1, par0)               # sets the evaluation date to day1
    for sid, (b, dc, z0, settle0) in state.items():
        try:
            rows[sid]["v_roll"] = price_with_spread(b, c_roll, z0, dc)
            rows[sid]["coupon"] = _coupons_between(b, settle0, b.settlementDate())
        except Exception as e:
            rows[sid]["error"] = f"roll: {e}"
    c1 = TreasuryCurve(day1, par1)
    for sid, (b, dc, z0, _) in state.items():
        if "error" in rows[sid]:
            continue
        try:
            rows[sid]["v_curve"] = price_with_spread(b, c1, z0, dc)
            rows[sid]["dirty1"] = px1[sid] + ql.BondFunctions.accruedAmount(b)
            rows[sid]["z1_bp"] = z_spread(b, px1[sid], c1, dc) * 1e4
        except Exception as e:
            rows[sid]["error"] = f"day1: {e}"

    # ---- Treasury basis: how actual Treasury prices moved relative to CMT --
    spec_by_id = {s.id: s for s in both}
    t1 = {sid: (spec_by_id[sid].maturity - day1).days / 365.25 for sid in state}
    tsy = [sid for sid in state if "error" not in rows[sid] and spec_by_id[sid].asset_type == "treasury"]
    basis_curve = treasury_basis_curve([t1[i] for i in tsy],
                                       [rows[i]["z1_bp"] - rows[i]["z0_bp"] for i in tsy]) \
        if treasury_basis and tsy else {}
    for sid, (b, dc, z0, _) in state.items():
        if "error" in rows[sid]:
            continue
        rows[sid]["basis_bp"] = _basis_at(basis_curve, t1[sid])
        rows[sid]["v_basis"] = price_with_spread(b, c1, z0 + rows[sid]["basis_bp"] * 1e-4, dc)

    out = []
    for s in both:
        r, scale = rows[s.id], s.par / 100.0
        rec = {"id": s.id, "name": s.name, "asset_type": s.asset_type, "sector": s.sector,
               "par": s.par, "clean0": s.clean_price, "clean1": px1[s.id], "error": r.get("error")}
        if rec["error"] is None:
            rec |= {
                "mv0": r["dirty0"] * scale, "mv1": r["dirty1"] * scale,
                "coupon_received": r["coupon"] * scale,
                "z0_bp": r["z0_bp"], "z1_bp": r["z1_bp"], "dz_bp": r["z1_bp"] - r["z0_bp"],
                "basis_bp": r["basis_bp"], "dz_ex_basis_bp": r["z1_bp"] - r["z0_bp"] - r["basis_bp"],
                "roll": (r["v_roll"] + r["coupon"] - r["v0_model"]) * scale,
                "curve": (r["v_curve"] - r["v_roll"]) * scale,
                "basis": (r["v_basis"] - r["v_curve"]) * scale,
                "spread": (r["dirty1"] - r["v_basis"]) * scale,
                "total": (r["dirty1"] + r["coupon"] - r["dirty0"]) * scale,
            }
            rec["residual"] = rec["total"] - rec["roll"] - rec["curve"] - rec["basis"] - rec["spread"]
        out.append(rec)
    bonds = pd.DataFrame(out)

    return Attribution(bonds=bonds, basis_curve=basis_curve,
                       added=_positions(day1, [s for s in specs1 if s.id not in ids0]),
                       removed=_positions(day0, [s for s in specs0 if s.id not in px1]))


def _positions(day: date, specs: list[BondSpec]) -> pd.DataFrame:
    rows = []
    for s in specs:
        try:
            mv = analyze(s, day).market_value
        except Exception:
            mv = s.clean_price * s.par / 100.0
        rows.append({"id": s.id, "name": s.name, "asset_type": s.asset_type, "sector": s.sector,
                     "coupon": s.coupon, "maturity": s.maturity, "par": s.par, "market_value": mv})
    return pd.DataFrame(rows, columns=["id", "name", "asset_type", "sector", "coupon", "maturity",
                                       "par", "market_value"])
