"""Textbook and reconciliation checks for the risk engine (no network needed)."""
from datetime import date
from pathlib import Path

import pytest

from fimon.data.sources import parse_ishares_csv
from fimon.engine.bonds import BondSpec, analyze, price_from_yield
from fimon.engine.curve import KEY_TENORS_Y, TreasuryCurve
from fimon.engine.risk import Portfolio, STANDARD_SCENARIOS
from fimon.portfolio import clean_holdings, snap_coupon

AS_OF = date(2026, 12, 11)
# Real Treasury par curve, 11 Dec 2026 (home.treasury.gov)
PAR = {1/12: 4.29, 1.5/12: 4.32, 2/12: 4.38, 0.25: 4.37, 4/12: 4.47, 0.5: 4.55, 1: 4.69,
       2: 4.74, 3: 4.72, 5: 4.73, 7: 4.80, 10: 4.88, 20: 5.30, 30: 5.26}


def ust(cpn, mat, px, par=1e6, cid="X"):
    return BondSpec(cid, cid, "treasury", cpn, mat, px, par)


def test_par_bond_yield_equals_coupon():
    a = analyze(ust(4.5, date(2036, 12, 14), 100.0), AS_OF)
    assert a.ytm * 100 == pytest.approx(4.5, abs=0.01)


def test_zero_coupon_macaulay_duration_equals_maturity():
    a = analyze(ust(0.0, date(2031, 12, 11), 80.0), AS_OF)
    assert a.mac_duration == pytest.approx(5.0, abs=0.01)


def test_price_yield_roundtrip():
    s = ust(3.25, date(2033, 5, 15), 95.12)
    a = analyze(s, AS_OF)
    assert price_from_yield(s, AS_OF, a.ytm) == pytest.approx(a.dirty_price, abs=1e-6)


def test_dv01_matches_one_bp_reprice():
    s = ust(4.0, date(2035, 2, 15), 96.0)
    a = analyze(s, AS_OF)
    up = price_from_yield(s, AS_OF, a.ytm + 1e-4)
    dn = price_from_yield(s, AS_OF, a.ytm - 1e-4)
    assert (dn - up) / 2 * s.par / 100 == pytest.approx(a.dv01, rel=1e-3)


def test_real_bond_matches_ishares():
    # GOVT holding 91282CDJ7: 1.375% Nov-2031 @ 85.30 -> iShares YTM 4.76, mod dur 4.65
    a = analyze(ust(1.375, date(2031, 11, 15), 85.30), AS_OF)
    assert a.ytm * 100 == pytest.approx(4.76, abs=0.02)
    assert a.mod_duration == pytest.approx(4.65, abs=0.05)


def test_treasury_coupon_snapping():
    assert snap_coupon(1.38, "treasury") == 1.375
    assert snap_coupon(4.63, "treasury") == 4.625
    assert snap_coupon(5.56, "corporate") == 5.56


@pytest.fixture(scope="module")
def port():
    specs = [ust(4.25, date(2031, 11, 15), 100.9, 5e6, "T1"),
             BondSpec("C1", "C1", "corporate", 4.5, date(2036, 5, 6), 98.2, 3e6),
             BondSpec("C2", "C2", "corporate", 5.3, date(2045, 3, 1), 97.1, 2e6),
             BondSpec("C3", "C3", "corporate", 3.0, date(2029, 8, 16), 96.5, 2e6)]
    return Portfolio(AS_OF, specs, TreasuryCurve(AS_OF, PAR))


def test_key_rate_dv01s_sum_to_parallel(port):
    krd = port.key_rate_dv01()
    assert list(krd.columns) == KEY_TENORS_Y
    assert krd.values.sum() == pytest.approx(port.parallel_dv01_full_reval(), rel=0.01)


def test_hedge_neutralises_buckets(port):
    h = port.hedge()
    assert abs(h["residual_dv01_after_hedge"]) < 1.0
    assert all(abs(v) < 1.0 for v in h["residual_bucket_dv01_after"].values())


def test_convexity_asymmetry(port):
    up = port.run_scenario(STANDARD_SCENARIOS[0])["pnl"]
    dn = port.run_scenario(STANDARD_SCENARIOS[1])["pnl"]
    assert up < 0 < dn and dn > -up   # positive convexity: gains exceed losses


def test_spread_shock_hits_only_corporates(port):
    r = port.run_scenario(STANDARD_SCENARIOS[4])
    assert r["pnl_by_type"]["treasury"] == pytest.approx(0, abs=1e-6)
    assert r["pnl_by_type"]["corporate"] < 0


def test_parse_ishares_layout():
    # Synthetic values in the real file layout (8 header lines, blank, table, blank, notice).
    text = (Path(__file__).parent / "fixtures" / "ishares_snippet.csv").read_text()
    as_of, df = parse_ishares_csv(text, "GOVT")
    assert as_of == date(2026, 12, 11)
    assert len(df) == 3
    clean = clean_holdings(df, "GOVT")
    assert len(clean) == 2                      # cash row dropped
    assert clean.iloc[0].coupon_pct == 1.375    # 1.38 restored to 1 3/8
    assert clean.iloc[0].par == 1_000_000_000.0


def test_curve_time_axis_moves_daily():
    # Regression: ActualActual(Bond) without a schedule counted whole months, so the
    # discount factor to a fixed date did not change between 10 and 15 Dec (no carry).
    from fimon.engine.bonds import to_ql
    m = to_ql(date(2036, 5, 6))
    dfs = [TreasuryCurve(date(2026, 12, d), PAR).handle.discount(m) for d in (10, 11, 14)]
    assert dfs[0] < dfs[1] < dfs[2]


def test_one_day_roll_earns_carry():
    # Unchanged curve and z-spread: a ~5% bond's dirty value grows by about yield x 3/365
    # from Fri to Mon settlement (plus a little roll-down on an upward-sloping curve).
    from fimon.engine.attribution import attribute
    from dataclasses import replace
    import QuantLib as ql
    from fimon.engine.bonds import build_bond, day_counter
    from fimon.engine.curve import price_with_spread, z_spread
    d0, d1 = date(2026, 12, 10), date(2026, 12, 11)
    s = BondSpec("C", "C", "corporate", 5.0, date(2036, 5, 6), 100.0, 1e6)
    b, dc = build_bond(s, d0), day_counter("corporate")
    z = z_spread(b, 100.0, TreasuryCurve(d0, PAR), dc)
    c1 = TreasuryCurve(d1, PAR)
    clean1 = price_with_spread(b, c1, z, dc) - ql.BondFunctions.accruedAmount(b)
    a = attribute(d0, [s], PAR, d1, [replace(s, clean_price=clean1)], PAR).bonds.iloc[0]
    carry = 1e6 * 0.05 * 3 / 365
    assert 0.8 * carry < a.roll < 1.5 * carry
