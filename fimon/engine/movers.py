"""What moved: credit-spread movers by issuer or sector, and the Treasury curve change.

Inputs are engine outputs only (the attribution table and the two par curves).
"""
from __future__ import annotations

import re

import pandas as pd

# Suffixes iShares appends to names that are not part of the issuer
_NOISE = re.compile(r"\b(MTN|144A|FXD-FLT|FXD-TO-FLT|FXD-FRN|FX-FRN|FRN|FXD|SR|SUB|NOTES?)\b")
_LEGAL = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LLC", "PLC", "LP", "LTD", "SA", "AG", "NV",
          "THE", "INCORPORATED", "LIMITED", "HOLDINGS", "HOLDING", "GROUP"}


def issuer_key(name: str) -> str:
    """Approximate issuer from an iShares holding name ("GOLDMAN SACHS GROUP INC/THE MTN"
    -> "GOLDMAN SACHS"). Strips parentheses (closed or cut off at the 34-character
    limit), program suffixes and trailing legal forms. Phase 2 replaces this with a
    hand-checked issuer map; treat groupings as approximate."""
    s = str(name).upper().replace("/THE", " ")
    s = re.sub(r"\([^)]*(\)|$)", " ", s)
    s = _NOISE.sub(" ", s)
    toks = s.replace(",", " ").split()
    while len(toks) > 1 and (toks[-1].strip(".") in _LEGAL or toks[-1] in ("&", "AND")):
        toks.pop()
    if len(toks) > 1 and toks[0] == "THE":
        toks.pop(0)
    return " ".join(toks)


def top_spread_movers(attr: pd.DataFrame, n: int = 10, by: str = "issuer",
                      col: str = "dz_ex_basis_bp") -> dict:
    """Corporate spread movers grouped by issuer or sector, MV-weighted (day-0 MV).

    col: dz_ex_basis_bp (credit move, net of the Treasury basis; default) or dz_bp
    (raw z-spread change vs the CMT curve). Returns the n widest and n tightest
    groups, each with its bond count, MV, spread levels and spread P&L (USD).
    If attr has a `data_flag` column (e.g. bonds whose published analytics showed a
    pricing-time issue in validation), each group also reports n_data_flags."""
    if by not in ("issuer", "sector"):
        raise ValueError("by must be 'issuer' or 'sector'")
    c = attr[(attr.asset_type == "corporate") & attr.error.isna()].copy()
    c["group"] = c.name.map(issuer_key) if by == "issuer" else c.sector
    c["w"] = c.mv0
    c["_flag"] = c["data_flag"].notna() if "data_flag" in c else False
    agg = c.groupby("group").apply(lambda g: pd.Series({
        "n_bonds": len(g),
        "mv0": g.w.sum(),
        "z0_bp": (g.w * g.z0_bp).sum() / g.w.sum(),
        "z1_bp": (g.w * g.z1_bp).sum() / g.w.sum(),
        "change_bp": (g.w * g[col]).sum() / g.w.sum(),
        "spread_pnl": g.spread.sum(),
        "n_data_flags": int(g._flag.sum()),
    }), include_groups=False)
    agg = agg.reset_index().rename(columns={"group": by})
    ints = ("n_bonds", "n_data_flags")
    rec = lambda df: [{k: (int(v) if k in ints else round(float(v), 2) if isinstance(v, float) else v)
                       for k, v in r.items()} for r in df.to_dict("records")]
    return {"by": by, "measure": col,
            "widest": rec(agg.nlargest(n, "change_bp")),
            "tightest": rec(agg.nsmallest(n, "change_bp"))}


_LABELS = {1: "1M", 2: "2M", 3: "3M", 4: "4M", 6: "6M", 12: "1Y", 24: "2Y", 36: "3Y", 60: "5Y",
           84: "7Y", 120: "10Y", 240: "20Y", 360: "30Y"}


def _by_label(par: dict[float, float]) -> dict[str, float]:
    out = {}
    for t, y in par.items():
        m = t * 12
        if abs(m - round(m)) < 1e-6 and round(m) in _LABELS:   # skips the 1.5-month bill
            out[_LABELS[round(m)]] = y
    return out


def curve_change(par0: dict[float, float], par1: dict[float, float]) -> dict:
    """Par-yield change by tenor (bp), and the change in the 2s10s and 5s30s slopes."""
    a, b = _by_label(par0), _by_label(par1)
    tenors = [t for t in _LABELS.values() if t in a and t in b]
    slope = lambda c, lo, hi: (c[hi] - c[lo]) * 100
    out = {"tenor_change_bp": {t: round((b[t] - a[t]) * 100, 2) for t in tenors},
           "level_day0_pct": {t: a[t] for t in tenors}, "level_day1_pct": {t: b[t] for t in tenors}}
    for name, lo, hi in (("2s10s", "2Y", "10Y"), ("5s30s", "5Y", "30Y")):
        if all(k in a and k in b for k in (lo, hi)):
            out[name] = {"day0_bp": round(slope(a, lo, hi), 2), "day1_bp": round(slope(b, lo, hi), 2),
                         "change_bp": round(slope(b, lo, hi) - slope(a, lo, hi), 2)}
    out["change_range_bp"] = change_ranges(out["tenor_change_bp"])
    return out


# Segments for precomputed ranges. Names avoid tenor labels so a single-tenor claim ("2y fell
# 5 bp") can't match a range endpoint.
CURVE_SEGMENTS = {"front_end": ("1M", "2M", "3M", "4M", "6M", "1Y"),
                  "belly_and_long_end": ("2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y")}


def change_ranges(changes: dict[str, float]) -> dict:
    """Smallest and largest change in each curve segment, so a writer quoting a range across
    tenors cites it instead of reading min and max itself (a recurring error: '4-5 bp from 2y
    through 30y' when the 3y fell 3)."""
    out = {}
    for name, tenors in CURVE_SEGMENTS.items():
        vals = [changes[t] for t in tenors if t in changes]
        if vals:
            out[name] = {"covers": " ".join(t for t in tenors if t in changes),
                         "min_bp": round(min(vals), 2), "max_bp": round(max(vals), 2)}
    return out
