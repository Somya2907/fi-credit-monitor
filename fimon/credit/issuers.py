"""Map LQD issuers to SEC filers (CIK).

Order of precedence:
  1. issuer_map.csv: hand-checked against SEC's ticker list / companyfacts for the
     largest issuers by weight. Records the relationship (same entity, or the
     parent whose consolidated financials stand in for a subsidiary issuer),
     whether the issuer is a financial, and issuers deliberately left unmapped.
  2. Automatic, for everything else: the issuer key (fimon.engine.movers.issuer_key)
     equals the normalised SEC title ("auto-exact"), or the best fuzzy match scores
     >= FUZZY_MIN ("auto-fuzzy"). Both are marked unchecked.
  3. Otherwise "unmapped": reported, never guessed.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

import pandas as pd

from ..engine.movers import issuer_key

OVERRIDES = Path(__file__).with_name("issuer_map.csv")
FUZZY_MIN = 0.92
# SEC entities that are vehicles, not operating issuers: never auto-match to them
# (e.g. "Citibank,N.A./ADR" is a depositary programme, not the bank)
_VEHICLE = re.compile(r"/ADR|\bADRS?\b|\bETF\b|\bETN\b|\bFUND\b|STRATS|\bSERIES\b|DEPOSITARY|\bTRUST SER")
# iShares sectors whose issuers fund a balance sheet with debt: EBITDA-based
# leverage and coverage are not meaningful for them
FINANCIAL_SECTORS = {"Banking", "Brokerage/Asset Managers/Exchanges", "Finance Companies", "Financial Other"}


def load_overrides(path: Path = OVERRIDES) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"cik": "Int64", "ticker": str}, keep_default_na=False,
                     na_values={"cik": [""]})
    df["financial"] = df.financial.astype(str).str.lower().eq("true")
    return df.set_index("issuer_key")


def normalise_title(title: str) -> str:
    """SEC title -> issuer key form ("BANK OF AMERICA CORP /DE/" -> "BANK OF AMERICA")."""
    t = re.sub(r"/[A-Z]{2,3}/?", " ", str(title).upper())      # state suffixes like /DE/, /MN
    return issuer_key(t.replace(",", " ").replace(".", " ").replace("  ", " "))


def issuer_table(lqd: pd.DataFrame) -> pd.DataFrame:
    """One row per issuer in an LQD holdings frame, by fund weight."""
    df = lqd[lqd.get("asset_class", "Fixed Income") == "Fixed Income"].copy()
    df["issuer"] = df.name.map(issuer_key)
    g = df.groupby("issuer").agg(weight_pct=("weight_pct", "sum"), n_bonds=("cusip", "size"),
                                 sector=("sector", lambda s: s.mode().iloc[0]))
    return g.sort_values("weight_pct", ascending=False).reset_index()


def map_issuers(issuers: pd.DataFrame, sec_titles: list[dict],
                overrides: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add cik / ticker / sec_title / method / relationship / financial / note columns.

    issuers: output of issuer_table. sec_titles: sources.sec_company_tickers()."""
    overrides = load_overrides() if overrides is None else overrides
    by_norm: dict[str, dict] = {}
    for r in sec_titles:                          # first ticker per CIK wins (common stock)
        if not _VEHICLE.search(r["title"].upper()):
            by_norm.setdefault(normalise_title(r["title"]), r)
    norms = list(by_norm)
    rows = []
    for r in issuers.itertuples():
        out = {"cik": None, "ticker": None, "sec_title": None, "method": "unmapped", "score": None,
               "relationship": None, "note": None,
               "financial": r.sector in FINANCIAL_SECTORS}
        if r.issuer in overrides.index:
            o = overrides.loc[r.issuer]
            out |= {"relationship": o.relationship, "note": o.note or None, "financial": bool(o.financial)}
            if pd.notna(o.cik):
                out |= {"cik": int(o.cik), "ticker": o.ticker or None, "sec_title": o.sec_title,
                        "method": "override (hand-checked)"}
            else:
                out["method"] = "unmapped (override)"
        elif r.issuer in by_norm:
            m = by_norm[r.issuer]
            out |= {"cik": m["cik"], "ticker": m["ticker"], "sec_title": m["title"],
                    "method": "auto-exact (unchecked)", "score": 1.0}
        else:
            best = difflib.get_close_matches(r.issuer, norms, n=1, cutoff=FUZZY_MIN)
            if best:
                m = by_norm[best[0]]
                out |= {"cik": m["cik"], "ticker": m["ticker"], "sec_title": m["title"],
                        "method": "auto-fuzzy (unchecked)",
                        "score": round(difflib.SequenceMatcher(None, r.issuer, best[0]).ratio(), 3)}
        rows.append(out)
    out = pd.concat([issuers.reset_index(drop=True), pd.DataFrame(rows)], axis=1)
    out["cik"] = out.cik.astype("Int64")
    return out


def coverage(mapped: pd.DataFrame, top_n: int = 40) -> dict:
    """How much of the fund is mapped, and how; plus the top-n issuers lacking an override."""
    w = mapped.weight_pct.sum()
    by = mapped.groupby(mapped.method.str.split(" ").str[0]).weight_pct.sum()
    top = mapped.head(top_n)
    return {
        "n_issuers": int(len(mapped)),
        "weight_pct_by_method": {k: round(float(v), 2) for k, v in by.items()},
        "weight_pct_mapped": round(float(mapped.loc[mapped.cik.notna(), "weight_pct"].sum()), 2),
        "weight_pct_total": round(float(w), 2),
        "top_n": top_n,
        "top_n_without_override": top.loc[~top.method.str.contains("override"), "issuer"].tolist(),
        "unmapped_top_n": top.loc[top.cik.isna(), ["issuer", "weight_pct", "note"]].to_dict("records"),
    }
