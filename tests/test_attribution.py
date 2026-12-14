"""P&L attribution: components reconcile, and each component isolates its own driver."""
from dataclasses import replace
from datetime import date

import pytest
import QuantLib as ql

from fimon.engine.attribution import attribute
from fimon.engine.bonds import BondSpec, build_bond, day_counter
from fimon.engine.curve import TreasuryCurve, price_with_spread, z_spread
from tests.test_engine import PAR

D0, D1 = date(2026, 12, 10), date(2026, 12, 11)     # Thu -> Fri: settles Fri 11th -> Mon 14th
SPECS0 = [
    BondSpec("T1", "T1", "treasury", 4.25, date(2031, 11, 15), 100.9, 5e6, "Treasuries"),
    BondSpec("C1", "ACME CORP MTN", "corporate", 4.5, date(2036, 5, 6), 98.2, 3e6, "Industrial"),
    BondSpec("C2", "BETA INC", "corporate", 5.3, date(2045, 3, 1), 97.1, 2e6, "Banking"),
    # pays a coupon on Mon 14 Dec: after day-0 settlement, on day-1 settlement
    BondSpec("C3", "GAMMA CO", "corporate", 5.0, date(2030, 12, 14), 101.0, 4e6, "Energy",
             issue_date=date(2020, 12, 14)),
]


def shifted(par, bp):
    return {t: y + bp / 100 for t, y in par.items()}


def day1_specs(par1, dz_bp=None):
    """Day-1 portfolio whose clean prices come from repricing on `par1` at the day-0
    z-spread plus dz_bp[id], so we know exactly what moved."""
    dz_bp = dz_bp or {}
    c0 = TreasuryCurve(D0, PAR)
    z0 = {}
    for s in SPECS0:
        b, dc = build_bond(s, D0), day_counter(s.asset_type)
        z0[s.id] = z_spread(b, s.clean_price, c0, dc)
    c1 = TreasuryCurve(D1, par1)
    out = []
    for s in SPECS0:
        b, dc = build_bond(s, D0), day_counter(s.asset_type)
        ql.Settings.instance().evaluationDate = ql.Date(D1.day, D1.month, D1.year)
        dirty = price_with_spread(b, c1, z0[s.id] + dz_bp.get(s.id, 0) * 1e-4, dc)
        out.append(replace(s, clean_price=dirty - ql.BondFunctions.accruedAmount(b)))
    return out


def test_components_sum_to_actual_change_within_a_dollar():
    s1 = day1_specs(shifted(PAR, 7), {"C1": 12, "C2": -8})
    a = attribute(D0, SPECS0, PAR, D1, s1, shifted(PAR, 7)).bonds.set_index("id")
    assert a.error.isna().all()
    for _, r in a.iterrows():
        assert r.roll + r.curve + r.basis + r.spread + r.residual == pytest.approx(r.total, abs=1e-6)
        assert abs(r.residual) < 1.0
    assert a.loc["C1", "spread"] < 0 < a.loc["C2", "spread"]      # wider loses, tighter gains
    assert a.loc["C1", "dz_bp"] == pytest.approx(12, abs=0.01)


def test_pure_curve_shift_gives_zero_spread_pnl():
    par1 = shifted(PAR, 10)
    a = attribute(D0, SPECS0, PAR, D1, day1_specs(par1), par1).bonds
    assert (a.spread.abs() < 1.0).all() and (a.basis.abs() < 1.0).all()
    assert (a.dz_bp.abs() < 0.01).all()
    assert (a.curve < 0).all()                                    # rates up, prices down


def test_treasury_basis_is_separated_from_credit():
    # Every bond, Treasury included, cheapens 2bp vs CMT: that is a Treasury basis move,
    # not a credit move. Corporate C1 also widens a further 5bp of genuine credit.
    s1 = day1_specs(PAR, {"T1": 2, "C1": 7, "C2": 2, "C3": 2})
    res = attribute(D0, SPECS0, PAR, D1, s1, PAR)
    a = res.bonds.set_index("id")
    assert list(res.basis_curve.values()) == pytest.approx([2.0], abs=0.01)
    assert (a.basis < 0).all()
    assert a.drop("C1").spread.abs().max() < 1.0
    assert a.loc["C1", "dz_ex_basis_bp"] == pytest.approx(5.0, abs=0.01)
    assert a.loc["C1", "spread"] < 0
    # switched off, the whole move lands in spread
    off = attribute(D0, SPECS0, PAR, D1, s1, PAR, treasury_basis=False).bonds.set_index("id")
    assert (off.basis == 0).all() and off.loc["C2", "spread"] < -100


def test_unchanged_market_is_all_roll_and_counts_the_coupon():
    a = attribute(D0, SPECS0, PAR, D1, day1_specs(PAR), PAR).bonds.set_index("id")
    assert (a.curve.abs() < 1e-6).all() and (a.spread.abs() < 1.0).all()
    assert a.roll.values == pytest.approx(a.total.values, abs=1.0)
    c3 = a.loc["C3"]
    assert c3.coupon_received == pytest.approx(2.5 * 4e6 / 100)   # one semiannual 5% coupon
    # the price drop on payment is offset by the coupon: what's left is ~3 days of carry
    assert c3.total == pytest.approx(4e6 * 0.05 * 3 / 365, rel=0.3)
    assert (a.drop("C3").coupon_received == 0).all()


def test_added_and_removed_reported_separately():
    s1 = day1_specs(PAR)[1:] + [BondSpec("N1", "NEW ISSUE", "corporate", 5.5, date(2031, 12, 1), 100.0,
                                         1e6, "Healthcare", issue_date=date(2026, 12, 1))]
    a = attribute(D0, SPECS0, PAR, D1, s1, PAR)
    assert list(a.added.id) == ["N1"] and list(a.removed.id) == ["T1"]
    assert set(a.bonds.id) == {"C1", "C2", "C3"}
    assert a.added.market_value.iloc[0] == pytest.approx(1e6 * (100 + 5.5 * 13 / 360) / 100, rel=1e-3)
    assert a.totals()["n_bonds"] == 3
