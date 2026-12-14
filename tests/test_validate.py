"""Settlement convention, first-coupon structure and mismatch-classifier rules.

All bonds are real LQD/GOVT holdings with iShares' published analytics, 11 Dec 2026."""
from datetime import date

import pandas as pd
import pytest

from fimon.engine.bonds import BondSpec, analyze, has_short_front_stub
from fimon.validate import ISHARES_SETTLEMENT_DAYS, compare

AS_OF = date(2026, 12, 11)


def corp(cpn, mat, px, accrual, **kw):
    return BondSpec("X", "X", "corporate", cpn, mat, px, 1e6, issue_date=accrual, **kw)


def test_settle_on_as_of_keeps_coupon_inside_trade_to_settlement_window():
    # VISA 4.15% 14-Dec-2035 @ 91.89; coupon pays 14 Dec, between trade (11th) and T+1 (14th).
    # iShares mod dur 7.18. T+0 includes that coupon; T+1 does not.
    s = corp(4.15, date(2035, 12, 14), 91.89, date(2015, 12, 14))
    assert analyze(s, AS_OF, ISHARES_SETTLEMENT_DAYS).mod_duration == pytest.approx(7.18, abs=0.01)
    assert analyze(s, AS_OF).mod_duration - 7.18 > 0.1


def test_settle_on_as_of_matches_short_discount_treasury():
    # T 0.625% 31-Dec-2027 @ 95.86 -> iShares YTM 4.69. Three days of pull-to-par
    # (Fri -> Mon settlement) are worth ~4bp of yield on a 1y discount note.
    s = BondSpec("T", "T", "treasury", 0.625, date(2027, 12, 31), 95.86, 1e6, issue_date=date(2020, 12, 31))
    assert analyze(s, AS_OF, 0).ytm * 100 == pytest.approx(4.69, abs=0.01)
    assert abs(analyze(s, AS_OF).ytm * 100 - 4.69) > 0.03


def test_long_first_coupon_reproduces_new_issue():
    # PROLOGIS 4.90% 15-Jun-2036, accrues from 23-Apr-2026 @ 93.70: iShares mod dur 7.19.
    s = corp(4.90, date(2036, 6, 15), 93.70, date(2026, 4, 23))
    assert has_short_front_stub(s)
    short = analyze(s, AS_OF, 0)
    long_ = analyze(BondSpec(**{**s.__dict__, "long_first_coupon": True}), AS_OF, 0)
    assert abs(short.mod_duration - 7.19) > 0.05
    assert long_.mod_duration == pytest.approx(7.19, abs=0.01)
    assert long_.accrued > short.accrued          # accrues from issue, not from the stub date


def test_no_stub_bond_unaffected_by_long_first_flag():
    s = corp(5.0, date(2034, 6, 15), 99.0, date(2024, 6, 15))
    assert not has_short_front_stub(s)
    a = analyze(s, AS_OF, 0)
    b = analyze(BondSpec(**{**s.__dict__, "long_first_coupon": True}), AS_OF, 0)
    assert a.mod_duration == b.mod_duration and a.ytm == b.ytm


def _holding(cusip, cpn, mat, px, accrual, ytm, mod, eff):
    return {"cusip": cusip, "name": cusip, "asset_type": "corporate", "sector": "Test", "fund": "LQD",
            "coupon_pct": cpn, "maturity": mat, "price": px, "par": 1e6, "accrual": accrual,
            "optionality_flag": False, "ishares_ytm_pct": ytm, "ishares_mod_duration": mod,
            "ishares_duration": eff}


# WOODSIDE 5.10% 12-Sep-2034: price 94.70 -> 95.07 on 11 Dec, iShares YTM left at 5.95
WOODSIDE = _holding("980236AR4", 5.10, date(2034, 9, 12), 95.07, date(2024, 9, 12), 5.95, 6.19, 6.17)
PROLOGIS = _holding("74340XCV1", 4.90, date(2036, 6, 15), 93.70, date(2026, 4, 23), 5.77, 7.19, 7.18)


def _classify(rows, prev=None):
    return compare(pd.DataFrame(rows), AS_OF, prev).set_index("cusip").explanation


def test_stale_price_rule_needs_prior_snapshot_and_a_reproduction():
    assert _classify([WOODSIDE])["980236AR4"] == "unexplained"
    prev = pd.DataFrame([{"cusip": "980236AR4", "price": 94.70, "ishares_ytm_pct": 5.95}])
    assert _classify([WOODSIDE], prev)["980236AR4"].startswith("explained: iShares YTM reflects prior-day")
    # a prior price that does not reproduce iShares' YTM explains nothing
    wrong = prev.assign(price=90.0)
    assert _classify([WOODSIDE], wrong)["980236AR4"] == "unexplained"


def test_long_first_coupon_rule():
    assert _classify([PROLOGIS])["74340XCV1"] == "explained: long first coupon (new issue)"
