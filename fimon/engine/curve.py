"""US Treasury curve: par yields -> bootstrapped discount curve (QuantLib).

Input is the Treasury's Daily Par Yield Curve (CMT) published on
home.treasury.gov. Each par yield is treated as a semiannual par bond priced
at 100 and bootstrapped into a log-linear discount curve. Tenors under one
year are bills quoted on a bond-equivalent basis; treating them as a single
coupon par instrument is a small, documented approximation.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import QuantLib as ql

from .bonds import CAL, COMP, FREQ, SETTLEMENT_DAYS, to_ql

# Treasury column label -> tenor in months
TENORS_M = {
    "1 Mo": 1, "1.5 Month": 1.5, "2 Mo": 2, "3 Mo": 3, "4 Mo": 4, "6 Mo": 6,
    "1 Yr": 12, "2 Yr": 24, "3 Yr": 36, "5 Yr": 60, "7 Yr": 84,
    "10 Yr": 120, "20 Yr": 240, "30 Yr": 360,
}
# Key-rate buckets used for key-rate durations and hedging
KEY_TENORS_Y = [0.5, 1, 2, 3, 5, 7, 10, 20, 30]
CURVE_DC = ql.Actual365Fixed()   # time axis of the discount curve (see _bootstrap)


class TreasuryCurve:
    def __init__(self, as_of: date, par_yields: dict[float, float]):
        """par_yields: {tenor_in_years: yield_in_percent}"""
        self.as_of = as_of
        self.par = dict(sorted(par_yields.items()))
        ql.Settings.instance().evaluationDate = to_ql(as_of)
        self.handle = ql.RelinkableYieldTermStructureHandle()
        self.handle.linkTo(self._bootstrap(self.par))

    # ---------- construction ----------
    def _bootstrap(self, par: dict[float, float]) -> ql.YieldTermStructure:
        dc = ql.ActualActual(ql.ActualActual.Bond)
        helpers = []
        settle = CAL.advance(to_ql(self.as_of), SETTLEMENT_DAYS, ql.Days)
        seen = set()
        for t, y in par.items():
            months = max(1, int(round(t * 12)))
            if months in seen:      # 1.5-month bill duplicates the 2-month pillar: skip it
                continue
            seen.add(months)
            term = ql.Period(months, ql.Months)
            step = term if months <= 6 else ql.Period(FREQ)   # bills: single cash flow
            helpers.append(ql.FixedRateBondHelper(
                ql.QuoteHandle(ql.SimpleQuote(100.0)), SETTLEMENT_DAYS, 100.0,
                ql.Schedule(settle, CAL.advance(settle, term), step, CAL,
                            ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, False),
                [y / 100.0], dc,
            ))
        # Log-linear discount (piecewise-flat forwards) keeps key-rate bumps local;
        # cubic schemes spread a single-node bump across the whole curve.
        # The curve's time axis is Actual/365F. ActualActual(Bond) without a coupon
        # schedule counts whole months (Dec 10 and Dec 15 -> same year fraction to a
        # given date), which removes carry over short horizons and blurs cash flows
        # within a month. The helpers above keep Act/Act (Bond) for coupon accrual.
        curve = ql.PiecewiseLogLinearDiscount(
            SETTLEMENT_DAYS, CAL, helpers, CURVE_DC)
        curve.enableExtrapolation()
        return curve

    def bumped(self, shifts_bp: dict[float, float]) -> "TreasuryCurve":
        """New curve with par yields shifted. shifts_bp: {tenor_years: bp}; tenors
        not listed are linearly interpolated between listed key points (flat beyond)."""
        keys = sorted(shifts_bp)
        new = {}
        for t, y in self.par.items():
            s = float(np.interp(t, keys, [shifts_bp[k] for k in keys]))
            new[t] = y + s / 100.0
        return TreasuryCurve(self.as_of, new)

    def parallel(self, bp: float) -> "TreasuryCurve":
        return TreasuryCurve(self.as_of, {t: y + bp / 100.0 for t, y in self.par.items()})

    def key_rate_bump(self, key: float, bp: float = 1.0) -> "TreasuryCurve":
        """Triangular bump centred on one key tenor (standard key-rate convention)."""
        ks = KEY_TENORS_Y
        i = ks.index(key)
        lo = ks[i - 1] if i > 0 else None
        hi = ks[i + 1] if i < len(ks) - 1 else None
        new = {}
        for t, y in self.par.items():
            if t == key or (lo is None and t < key) or (hi is None and t > key):
                w = 1.0
            elif lo is not None and lo < t < key:
                w = (t - lo) / (key - lo)
            elif hi is not None and key < t < hi:
                w = (hi - t) / (hi - key)
            else:
                w = 0.0
            new[t] = y + w * bp / 100.0
        return TreasuryCurve(self.as_of, new)

    # ---------- queries ----------
    def par_yield_at(self, t_years: float) -> float:
        """Linearly interpolated par yield (percent). Used for G-spreads."""
        ts, ys = zip(*self.par.items())
        return float(np.interp(t_years, ts, ys))


def years_between(a: date, b: date) -> float:
    return (b - a).days / 365.25


def g_spread_bp(ytm: float, maturity: date, curve: TreasuryCurve) -> float:
    """Bond yield minus interpolated Treasury par yield, in bp."""
    return (ytm * 100.0 - curve.par_yield_at(years_between(curve.as_of, maturity))) * 100.0


def z_spread(bond: ql.Bond, clean_price: float, curve: TreasuryCurve, dc: ql.DayCounter) -> float:
    """Constant spread over the zero curve that reprices the bond (decimal)."""
    return ql.BondFunctions.zSpread(
        bond, ql.BondPrice(clean_price, ql.BondPrice.Clean), curve.handle.currentLink(),
        dc, COMP, FREQ)


def price_with_spread(bond: ql.Bond, curve: TreasuryCurve, zspread: float,
                      dc: ql.DayCounter) -> float:
    """Dirty price per 100 discounting on curve + z-spread."""
    zc = ql.ZeroSpreadedTermStructure(
        ql.YieldTermStructureHandle(curve.handle.currentLink()),
        ql.QuoteHandle(ql.SimpleQuote(zspread)), COMP, FREQ, dc)
    bond.setPricingEngine(ql.DiscountingBondEngine(ql.YieldTermStructureHandle(zc)))
    return bond.dirtyPrice()
