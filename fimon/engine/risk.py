"""Portfolio risk: aggregation, key-rate durations, scenarios, CS01 and hedging.

All repricing is full revaluation: shift the Treasury curve and/or credit
spreads, rebuild the discount curve, reprice every bond at its fixed z-spread.
No duration approximations are used for scenario P&L.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd
import QuantLib as ql

from .bonds import BondSpec, analyze, build_bond, day_counter
from .curve import KEY_TENORS_Y, TreasuryCurve, g_spread_bp, price_with_spread, years_between, z_spread


@dataclass
class Scenario:
    name: str
    rate_shifts_bp: dict[float, float]          # {tenor_years: bp}; one key = parallel
    spread_shift_pct: float = 0.0               # corporates: spread *= (1 + pct)  (DTS-style)
    spread_shift_bp: float = 0.0                # corporates: + absolute bp
    description: str = ""


STANDARD_SCENARIOS = [
    Scenario("rates +100bp", {1: 100, 30: 100}, description="Parallel shift up 100bp"),
    Scenario("rates -100bp", {1: -100, 30: -100}, description="Parallel shift down 100bp"),
    Scenario("bear steepener", {2: 0, 10: 25, 30: 50}, description="Long end sells off, front end anchored"),
    Scenario("bull flattener", {2: 0, 10: -25, 30: -50}, description="Long end rallies, front end anchored"),
    Scenario("spreads +30%", {1: 0, 30: 0}, spread_shift_pct=0.30, description="IG spreads widen 30% of current level"),
    Scenario("risk-off", {1: -50, 30: -50}, spread_shift_pct=0.60,
             description="Flight to quality: Treasuries rally 50bp, IG spreads widen 60%"),
]


@dataclass
class Portfolio:
    as_of: date
    specs: list[BondSpec]
    curve: TreasuryCurve
    bonds: pd.DataFrame = field(init=False)

    def __post_init__(self):
        self._ql = {}
        rows = []
        for s in self.specs:
            try:
                a = analyze(s, self.as_of)
                b = build_bond(s, self.as_of)
                dc = day_counter(s.asset_type)
                zs = z_spread(b, s.clean_price, self.curve, dc)
            except Exception as e:  # unpriceable bond: keep a record, exclude from risk
                rows.append({"id": s.id, "name": s.name, "error": str(e)})
                continue
            self._ql[s.id] = (b, dc, zs, s)
            rows.append({
                **asdict(a), "name": s.name, "asset_type": s.asset_type, "sector": s.sector,
                "coupon": s.coupon, "maturity": s.maturity, "clean_price": s.clean_price,
                "par": s.par, "years_to_maturity": years_between(self.as_of, s.maturity),
                "g_spread_bp": g_spread_bp(a.ytm, s.maturity, self.curve),
                "z_spread_bp": zs * 1e4,
                "cs01": a.dv01 if s.asset_type == "corporate" else 0.0,
                "error": None,
            })
        self.bonds = pd.DataFrame(rows)

    # ---------- summary ----------
    def summary(self) -> dict:
        ok = self.bonds[self.bonds.error.isna()]
        mv = ok.market_value.sum()
        w = ok.market_value / mv
        corp = ok[ok.asset_type == "corporate"]
        return {
            "as_of": str(self.as_of),
            "n_bonds": int(len(ok)),
            "n_unpriced": int(self.bonds.error.notna().sum()),
            "market_value": float(mv),
            "yield_pct": float((w * ok.ytm).sum() * 100),
            "mod_duration": float((w * ok.mod_duration).sum()),
            "convexity": float((w * ok.convexity).sum()),
            "dv01": float(ok.dv01.sum()),
            "cs01": float(ok.cs01.sum()),
            "corp_weight_pct": float(corp.market_value.sum() / mv * 100),
            "corp_avg_g_spread_bp": float(np.average(corp.g_spread_bp, weights=corp.market_value))
            if len(corp) else None,
        }

    # ---------- repricing ----------
    def _reprice(self, curve: TreasuryCurve, spread_pct=0.0, spread_bp=0.0) -> pd.Series:
        out = {}
        for bid, (b, dc, zs, s) in self._ql.items():
            z = zs
            if s.asset_type == "corporate":
                z = zs * (1 + spread_pct) + spread_bp * 1e-4
            out[bid] = price_with_spread(b, curve, z, dc) * s.par / 100.0
        return pd.Series(out)

    def base_values(self) -> pd.Series:
        if not hasattr(self, "_base"):
            self._base = self._reprice(self.curve)
        return self._base

    def run_scenario(self, sc: Scenario) -> dict:
        shocked = self.curve.bumped(sc.rate_shifts_bp)
        new = self._reprice(shocked, sc.spread_shift_pct, sc.spread_shift_bp)
        pnl = new - self.base_values()
        by_type = pnl.groupby(self.bonds.set_index("id").loc[pnl.index, "asset_type"]).sum()
        return {
            "scenario": sc.name, "description": sc.description,
            "pnl": float(pnl.sum()),
            "pnl_pct": float(pnl.sum() / self.base_values().sum() * 100),
            "pnl_by_type": {k: float(v) for k, v in by_type.items()},
            "worst_bonds": pnl.nsmallest(5).round(0).to_dict(),
        }

    def key_rate_dv01(self) -> pd.DataFrame:
        """Per-bond key-rate DV01 (USD per +1bp at each key tenor, positive = loss)."""
        base = self.base_values()
        cols = {}
        for k in KEY_TENORS_Y:
            cols[k] = base - self._reprice(self.curve.key_rate_bump(k, 1.0))
        return pd.DataFrame(cols)

    def parallel_dv01_full_reval(self) -> float:
        """Portfolio DV01 by full repricing (+1bp parallel). Cross-checks analytic DV01."""
        return float((self.base_values() - self._reprice(self.curve.parallel(1.0))).sum())

    # ---------- hedging ----------
    def hedge(self, krd: pd.DataFrame | None = None,
              instruments_y: tuple[int, ...] = (2, 5, 10, 30)) -> dict:
        """Size short positions in par Treasuries to neutralise key-rate DV01.

        Returns a single-instrument (10y) DV01 hedge and a bucketed hedge that
        neutralises DV01 in the 2y / 5y / 10y / 30y buckets."""
        krd = self.key_rate_dv01() if krd is None else krd
        target = krd.sum().values                                  # USD/bp by key tenor
        H = np.column_stack([self._par_treasury_krd(t) for t in instruments_y])  # per $1 face
        # Map each key tenor onto the two neighbouring hedge instruments (linear split),
        # then solve the square bucket system exactly.
        W = np.zeros((len(KEY_TENORS_Y), len(instruments_y)))
        for i, k in enumerate(KEY_TENORS_Y):
            j = np.searchsorted(instruments_y, k)
            if j == 0:
                W[i, 0] = 1
            elif j >= len(instruments_y):
                W[i, -1] = 1
            else:
                lo, hi = instruments_y[j - 1], instruments_y[j]
                W[i, j - 1], W[i, j] = (hi - k) / (hi - lo), (k - lo) / (hi - lo)
        face = np.linalg.solve(W.T @ H, W.T @ target)
        residual = target - H @ face
        ten = self._par_treasury_krd(10)
        single = target.sum() / ten.sum()
        return {
            "portfolio_dv01": float(target.sum()),
            "single_10y_short_face": float(single),
            "bucket_hedge_short_face": {f"{t}y": float(f) for t, f in zip(instruments_y, face)},
            "bucket_dv01_before": dict(zip([f"{t}y" for t in instruments_y], (W.T @ target).round(0).tolist())),
            "residual_bucket_dv01_after": dict(zip([f"{t}y" for t in instruments_y], (W.T @ residual).round(0).tolist())),
            "residual_dv01_after_hedge": float(residual.sum()),
        }

    def _par_treasury_krd(self, years: int) -> np.ndarray:
        cpn = self.curve.par_yield_at(years)
        mat = self.as_of.replace(year=self.as_of.year + years)
        spec = BondSpec(f"UST{years}Y", f"Par UST {years}y", "treasury", cpn, mat, 100.0, 1.0)
        b, dc = build_bond(spec, self.as_of), day_counter("treasury")
        zs = z_spread(b, 100.0, self.curve, dc)
        base = price_with_spread(b, self.curve, zs, dc) / 100.0
        return np.array([base - price_with_spread(b, self.curve.key_rate_bump(k), zs, dc) / 100.0
                         for k in KEY_TENORS_Y])
