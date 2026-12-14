"""Spread movers, curve change and relative value."""
import numpy as np
import pandas as pd
import pytest

from fimon.engine.movers import curve_change, issuer_key, top_spread_movers
from fimon.engine.relval import huber_fit, relative_value
from tests.test_engine import PAR


@pytest.mark.parametrize("raw, key", [
    ("BANK OF AMERICA CORP MTN", "BANK OF AMERICA"),
    ("BANK OF AMERICA CORP (FXD-FRN) MTN", "BANK OF AMERICA"),
    ("GOLDMAN SACHS GROUP INC/THE MTN", "GOLDMAN SACHS"),
    ("COMMONWEALTH BANK OF AUSTRALIA (NE MTN", "COMMONWEALTH BANK OF AUSTRALIA"),
    ("HSBC HOLDINGS PLC FXD-TO-FLT MTN", "HSBC"),
    ("CHENIERE ENERGY INC 144A", "CHENIERE ENERGY"),
    ("AMAZON.COM INC", "AMAZON.COM"),
    ("ELI LILLY AND COMPANY", "ELI LILLY"),
    ("THE CIGNA GROUP", "CIGNA"),
    ("THE WALT DISNEY COMPANY", "WALT DISNEY"),
])
def test_issuer_key(raw, key):
    assert issuer_key(raw) == key


def _attr():
    return pd.DataFrame([
        # issuer ACME: MV 3:1, credit move 10bp and 2bp -> MV-weighted 8bp
        dict(id="A1", name="ACME CORP MTN", sector="Industrial", mv0=3e6, z0_bp=100, z1_bp=110, dz_bp=12, dz_ex_basis_bp=10, spread=-900),
        dict(id="A2", name="ACME CORP", sector="Industrial", mv0=1e6, z0_bp=80, z1_bp=82, dz_bp=4, dz_ex_basis_bp=2, spread=-50),
        dict(id="B1", name="BETA INC", sector="Banking", mv0=2e6, z0_bp=90, z1_bp=85, dz_bp=-3, dz_ex_basis_bp=-5, spread=400),
        dict(id="T1", name="TREASURY NOTE", sector="Treasuries", mv0=9e6, z0_bp=1, z1_bp=3, dz_bp=2, dz_ex_basis_bp=0, spread=0),
    ]).assign(asset_type=lambda d: np.where(d.id == "T1", "treasury", "corporate"), error=None)


def test_spread_movers_mv_weighted_and_corporates_only():
    m = top_spread_movers(_attr(), n=5, by="issuer")
    top = m["widest"][0]
    assert top["issuer"] == "ACME" and top["n_bonds"] == 2
    assert top["change_bp"] == pytest.approx(8.0)
    assert top["z1_bp"] == pytest.approx((3 * 110 + 82) / 4)
    assert top["spread_pnl"] == pytest.approx(-950)
    assert m["tightest"][0]["issuer"] == "BETA"
    assert all(r["issuer"] != "TREASURY NOTE" for r in m["widest"])


def test_spread_movers_by_sector_and_raw_measure():
    m = top_spread_movers(_attr(), n=5, by="sector", col="dz_bp")
    assert m["widest"][0]["sector"] == "Industrial"
    assert m["widest"][0]["change_bp"] == pytest.approx(10.0)       # (3*12 + 1*4) / 4
    with pytest.raises(ValueError):
        top_spread_movers(_attr(), by="rating")


def test_curve_change_slopes():
    par1 = {t: y + (5 if t >= 10 else 0) / 100 for t, y in PAR.items()}   # long end +5bp
    c = curve_change(PAR, par1)
    assert c["tenor_change_bp"]["2Y"] == 0 and c["tenor_change_bp"]["10Y"] == pytest.approx(5)
    assert c["2s10s"]["change_bp"] == pytest.approx(5)
    assert c["5s30s"]["change_bp"] == pytest.approx(5)
    assert c["2s10s"]["day0_bp"] == pytest.approx((4.88 - 4.74) * 100)
    assert "1.5M" not in c["tenor_change_bp"]


def test_huber_fit_ignores_outlier():
    x = np.linspace(0, 3, 30)
    y = 50 + 20 * x
    y[5] += 500
    a, b = huber_fit(x, y)
    assert a == pytest.approx(50, abs=0.5) and b == pytest.approx(20, abs=0.5)


def test_relative_value_flags_planted_cheap_and_rich():
    dur = np.linspace(1, 15, 40)
    spread = 60 + 25 * np.log(dur) + 3 * np.sin(np.arange(40))         # deterministic noise
    spread[10] += 40
    spread[30] -= 40
    df = pd.DataFrame({"id": [f"B{i}" for i in range(40)], "name": "X", "sector": "Banking",
                       "asset_type": "corporate", "mod_duration": dur, "z_spread_bp": spread})
    rv = relative_value(df).set_index("id")
    assert set(rv.index[rv.flag == "cheap"]) == {"B10"}
    assert set(rv.index[rv.flag == "rich"]) == {"B30"}
    assert rv.loc["B10", "residual_bp"] == pytest.approx(40, abs=4)
    # small sectors and excluded bonds are left out
    assert relative_value(df.head(10)).empty
    assert "B10" not in relative_value(df, exclude_ids={"B10"}).id.values


def test_sd_floor_stops_flagging_quote_noise():
    # A very tight issuer curve (0.5bp scatter): a 6bp deviation is noise, not value
    dur = np.linspace(2, 12, 8)
    spread = 80 + 15 * np.log(dur) + 0.5 * np.sin(np.arange(8))
    spread[3] += 6
    df = pd.DataFrame({"id": [f"B{i}" for i in range(8)], "name": "ACME CORP", "sector": "Industrial",
                       "asset_type": "corporate", "mod_duration": dur, "z_spread_bp": spread})
    rv = relative_value(df, by="issuer")
    assert (rv.peer_group == "ACME").all() and (rv.robust_sd_bp == 5.0).all()
    assert (rv.flag == "").all()
    assert (relative_value(df, by="issuer", min_sd_bp=0.1).flag == "cheap").sum() == 1


def test_spread_movers_count_data_flags():
    a = _attr().assign(data_flag=[None, "pricing-time", "pricing-time", None])
    m = top_spread_movers(a, n=5, by="issuer")
    assert {r["issuer"]: r["n_data_flags"] for r in m["widest"]} == {"ACME": 1, "BETA": 1}
    assert isinstance(m["widest"][0]["n_bonds"], int)


def test_change_ranges_cover_each_segment():
    from fimon.engine.movers import change_ranges

    changes = {"1M": 0.0, "3M": 1.0, "6M": 1.0, "1Y": -1.0, "2Y": -4.0, "3Y": -3.0, "5Y": -5.0, "10Y": -5.0, "30Y": -4.0}
    r = change_ranges(changes)
    assert r["front_end"] == {"covers": "1M 3M 6M 1Y", "min_bp": -1.0, "max_bp": 1.0}
    assert r["belly_and_long_end"] == {"covers": "2Y 3Y 5Y 10Y 30Y", "min_bp": -5.0, "max_bp": -3.0}
    assert change_ranges({}) == {}
