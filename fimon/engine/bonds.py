"""Bond-level analytics built on QuantLib.

Every number the agents later report comes from here (or from risk.py),
never from an LLM. Conventions:
  * US corporates : 30/360 (Bond Basis), semiannual coupons
  * US Treasuries : Actual/Actual (Bond), semiannual coupons
  * Yields        : semiannual compounding, the US street convention
  * Settlement    : T+1 business day (US government calendar)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import QuantLib as ql

CAL = ql.UnitedStates(ql.UnitedStates.GovernmentBond)
SETTLEMENT_DAYS = 1
FREQ = ql.Semiannual
COMP = ql.Compounded


def to_ql(d: date) -> ql.Date:
    return ql.Date(d.day, d.month, d.year)


def day_counter(asset_type: str) -> ql.DayCounter:
    if asset_type == "treasury":
        return ql.ActualActual(ql.ActualActual.Bond)
    return ql.Thirty360(ql.Thirty360.BondBasis)


@dataclass
class BondSpec:
    """Static description of one bond position."""
    id: str                 # CUSIP
    name: str
    asset_type: str         # "treasury" | "corporate"
    coupon: float           # percent, e.g. 4.25
    maturity: date
    clean_price: float      # per 100 face
    par: float              # face amount held (USD)
    sector: str = ""
    issue_date: date | None = None   # first accrual date; sets the first (stub) coupon period
    long_first_coupon: bool = False  # merge a short front stub into one long first coupon


def build_bond(spec: BondSpec, as_of: date, settlement_days: int = SETTLEMENT_DAYS) -> ql.FixedRateBond:
    """Build a bullet fixed-rate bond. Coupon dates roll backward from maturity.

    settlement_days=0 settles on the as-of date (iShares' convention for its
    published analytics); the default T+1 is the US street convention."""
    ql.Settings.instance().evaluationDate = to_ql(as_of)
    mat = to_ql(spec.maturity)
    issue = to_ql(spec.issue_date) if spec.issue_date else mat - ql.Period(50, ql.Years)
    # Month-end maturities (e.g. Mar 31) pay on month-ends (Sep 30, Mar 31)
    eom = ql.Date.isEndOfMonth(mat)
    sched = ql.Schedule(
        issue, mat, ql.Period(FREQ), CAL,
        ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, eom,
    )
    if spec.long_first_coupon:
        sched = _merge_short_front_stub(sched)
    dc = day_counter(spec.asset_type)
    if spec.coupon == 0:
        return ql.ZeroCouponBond(settlement_days, CAL, 100.0, mat)
    return ql.FixedRateBond(settlement_days, 100.0, sched, [spec.coupon / 100.0], dc)


def _merge_short_front_stub(sched: ql.Schedule) -> ql.Schedule:
    """Off-cycle new issues pay either a short first coupon or a long one. Backward
    generation always gives a short front stub; this merges it into the next period."""
    d = list(sched)
    if len(d) > 2 and d[0] > d[1] - ql.Period(FREQ):
        return ql.Schedule([d[0]] + d[2:], CAL, ql.Unadjusted)
    return sched


def has_short_front_stub(spec: BondSpec) -> bool:
    """True if the backward-generated schedule starts with a short first period."""
    if spec.issue_date is None or spec.coupon == 0:
        return False
    d = list(ql.Schedule(to_ql(spec.issue_date), to_ql(spec.maturity), ql.Period(FREQ), CAL,
                         ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward,
                         ql.Date.isEndOfMonth(to_ql(spec.maturity))))
    return len(d) > 2 and d[0] > d[1] - ql.Period(FREQ)


@dataclass
class BondAnalytics:
    id: str
    ytm: float              # decimal
    mod_duration: float     # years
    mac_duration: float
    convexity: float
    dirty_price: float      # per 100
    accrued: float
    dv01: float             # USD for the position, per +1bp (positive = loses value)
    market_value: float     # USD dirty


def analyze(spec: BondSpec, as_of: date, settlement_days: int = SETTLEMENT_DAYS) -> BondAnalytics:
    bond = build_bond(spec, as_of, settlement_days)
    dc = day_counter(spec.asset_type)
    price = ql.BondPrice(spec.clean_price, ql.BondPrice.Clean)
    y = ql.BondFunctions.bondYield(bond, price, dc, COMP, FREQ)
    rate = ql.InterestRate(y, dc, COMP, FREQ)
    mod = ql.BondFunctions.duration(bond, rate, ql.Duration.Modified)
    mac = ql.BondFunctions.duration(bond, rate, ql.Duration.Macaulay)
    cvx = ql.BondFunctions.convexity(bond, rate)
    accrued = ql.BondFunctions.accruedAmount(bond)
    dirty = spec.clean_price + accrued
    scale = spec.par / 100.0
    dv01 = dirty * mod * 1e-4 * scale
    return BondAnalytics(
        id=spec.id, ytm=y, mod_duration=mod, mac_duration=mac, convexity=cvx,
        dirty_price=dirty, accrued=accrued, dv01=dv01, market_value=dirty * scale,
    )


def price_from_yield(spec: BondSpec, as_of: date, y: float,
                     settlement_days: int = SETTLEMENT_DAYS) -> float:
    """Dirty price per 100 at yield y (decimal). Used for full-revaluation checks."""
    bond = build_bond(spec, as_of, settlement_days)
    dc = day_counter(spec.asset_type)
    return bond.dirtyPrice(y, dc, COMP, FREQ)
