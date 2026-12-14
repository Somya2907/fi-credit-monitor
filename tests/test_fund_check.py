"""Fund-level reconciliation and fund-page parsing (no network)."""
import html
import json
from datetime import date

import pandas as pd
import pytest

from fimon.data.sources import parse_fund_characteristics
from fimon.engine.curve import TreasuryCurve
from fimon.validate import fund_level_check
from tests.test_engine import AS_OF, PAR


def _obj(name, value, as_of=20261211):
    return {"name": name, "visible": True, "asOfDate": as_of, "label": name, "value": value,
            "fullName": f"fundamentalsAndRisk.{name}"}


def test_parse_fund_characteristics_from_escaped_page_json():
    blob = json.dumps({"a": _obj("modelOad", 7.58866), "b": _obj("optionAdjustedSpread", 100.78),
                       "c": _obj("unrelated", 1.0)}, separators=(",", ":"))
    page = f"<html><div data='{html.escape(blob)}'></div></html>"
    fc = parse_fund_characteristics(page)
    assert fc["effective_duration"] == {"value": 7.58866, "label": "modelOad", "as_of": "2026-12-11"}
    assert fc["oas_bp"]["value"] == 100.78
    assert "unrelated" not in fc


def _raw():
    bond = dict(sector="Test", asset_class="Fixed Income", weight_pct=49.5, par=1e6, accrual=None)
    return pd.DataFrame([
        {**bond, "cusip": "A", "name": "A", "coupon_pct": 5.0, "maturity": date(2031, 6, 15), "price": 99.0,
         "ishares_ytm_pct": 5.23, "ishares_mod_duration": 3.9, "ishares_duration": 3.8},
        {**bond, "cusip": "B", "name": "B", "coupon_pct": 4.0, "maturity": date(2045, 3, 1), "price": 85.0,
         "ishares_ytm_pct": 5.30, "ishares_mod_duration": 11.6, "ishares_duration": 11.2},
        {"cusip": "CASH", "name": "CASH", "sector": "Cash", "asset_class": "Money Market", "weight_pct": 1.0,
         "par": 1e4, "price": 1.0, "coupon_pct": 4.1, "maturity": None, "accrual": None},
    ])


def test_fund_bridge_adds_up_and_applies_cash_drag():
    pub = {"effective_duration": {"value": 7.0, "as_of": "2026-12-11"},
           "oas_bp": {"value": 90.0, "as_of": "2026-12-11"}}
    res = fund_level_check(_raw(), TreasuryCurve(AS_OF, PAR), AS_OF, pub)
    e = res["effective_duration"]
    assert res["cash_weight_pct"] == pytest.approx(1.0)
    assert e["reconstructed_fund_effective_duration"] == pytest.approx(
        e["ishares_bond_effective_duration_mv_weighted"] * 0.99, abs=1e-3)
    assert e["ours_bullet_mod_duration"] + sum(e["bridge"].values()) == pytest.approx(e["published"], abs=2e-3)
    s = res["spread_bp"]
    assert s["gap_z_call_adjusted_vs_oas"] == pytest.approx(90.0 - s["ours_z_spread_call_adjusted"], abs=1e-3)


def test_fund_check_refuses_mismatched_dates():
    pub = {"effective_duration": {"value": 7.0, "as_of": "2026-12-10"},
           "oas_bp": {"value": 90.0, "as_of": "2026-12-10"}}
    with pytest.raises(ValueError, match="dated"):
        fund_level_check(_raw(), TreasuryCurve(AS_OF, PAR), AS_OF, pub)
