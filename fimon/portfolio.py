"""Turn raw iShares holdings into BondSpecs, and build a model bank portfolio.

The model portfolio is real bonds at real prices; only the position sizes are
an assumption: each fund's holdings are scaled to a chosen dollar allocation
(default: $600mm Treasuries via GOVT + $400mm IG corporates via LQD).
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from .engine.bonds import BondSpec

DEFAULT_ALLOCATION = {"GOVT": 600e6, "LQD": 400e6}
OPTION_GAP_YEARS = 0.25   # |effective - modified duration| above this => optionality / fix-to-float


def snap_coupon(coupon_pct: float, asset_type: str) -> float:
    """iShares rounds coupons to 2dp (1.375 -> 1.38). Treasury coupons are
    multiples of 1/8, so they can be restored exactly; corporates cannot."""
    if asset_type == "treasury":
        return round(coupon_pct * 8) / 8
    return coupon_pct


def clean_holdings(df: pd.DataFrame, fund: str) -> pd.DataFrame:
    """Keep fixed-rate bonds with usable terms; tag asset type and optionality."""
    df = df.copy()
    if "asset_class" in df:
        df = df[df.asset_class == "Fixed Income"]
    df = df.dropna(subset=["price", "coupon_pct", "maturity", "par"])
    df = df[(df.price > 0) & (df.par > 0)]
    df["asset_type"] = "treasury" if fund == "GOVT" else "corporate"
    df["coupon_pct"] = [snap_coupon(c, t) for c, t in zip(df.coupon_pct, df.asset_type)]
    gap = (df.ishares_duration - df.ishares_mod_duration).abs()
    name = df.get("name", pd.Series("", index=df.index)).fillna("")
    df["optionality_flag"] = (gap > OPTION_GAP_YEARS) | name.str.contains("FXD-FRN|FRN", regex=True)
    df["fund"] = fund
    return df


def to_specs(df: pd.DataFrame, scale: float = 1.0) -> list[BondSpec]:
    return [
        BondSpec(id=r.cusip, name=str(getattr(r, "name", r.cusip)), asset_type=r.asset_type,
                 coupon=float(r.coupon_pct), maturity=r.maturity, clean_price=float(r.price),
                 par=float(r.par) * scale, sector=str(r.sector),
                 issue_date=getattr(r, "accrual", None) if pd.notna(getattr(r, "accrual", None)) else None)
        for r in df.itertuples()
    ]


def model_portfolio(holdings: dict[str, pd.DataFrame],
                    allocation: dict[str, float] = DEFAULT_ALLOCATION) -> list[BondSpec]:
    """Scale each fund's real holdings to a dollar allocation."""
    specs = []
    for fund, dollars in allocation.items():
        df = holdings[fund]
        mv = (df.price / 100 * df.par).sum()
        specs += to_specs(df, scale=dollars / mv)
    return specs


def load_sample(path) -> pd.DataFrame:
    """Load the pipe-separated sample used for offline tests."""
    df = pd.read_csv(path, sep="|", dtype={"cusip": str})
    df = df.rename(columns={"coupon": "coupon_pct", "ytm": "ishares_ytm_pct",
                            "mod_dur": "ishares_mod_duration", "eff_dur": "ishares_duration"})
    df["maturity"] = pd.to_datetime(df.maturity, format="%b %d, %Y").dt.date
    df["accrual"] = pd.to_datetime(df.accrual, format="%b %d, %Y").dt.date
    df["name"] = df.cusip
    return df


def apply_call_adjustments(specs: list[BondSpec], validation: pd.DataFrame) -> list[BondSpec]:
    """For bonds the validator classified as priced-to-call one year early
    (fix-to-float / par call), model them to that date, consistent with iShares."""
    from dataclasses import replace
    called = set(validation.loc[validation.explanation.str.contains("call 1y", na=False), "cusip"])
    return [replace(s, maturity=s.maturity.replace(year=s.maturity.year - 1)) if s.id in called else s
            for s in specs]
