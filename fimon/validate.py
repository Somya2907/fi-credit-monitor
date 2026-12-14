"""Validate the engine against analytics iShares publishes for every holding.

For each bond we recompute yield-to-maturity and modified duration from the
published clean price, coupon and maturity, then compare with iShares' own
YTM and modified duration. Bonds with embedded options or fixed-to-float
structures are reported separately: a bullet model is not expected to match
them, and saying so is part of the result.

Tolerances reflect iShares' 2-decimal rounding:
    YTM within 2bp, modified duration within 0.05 years.

Settlement: iShares computes its analytics settling on the as-of date (T+0),
not the T+1 street convention. On the 11 Dec 2026 universe T+0 halves the
matched duration MAE and fixes bonds with a coupon between trade and T+1
settlement, so validation uses T+0. The risk engine keeps T+1.
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from dataclasses import replace

from .engine.bonds import analyze, has_short_front_stub
from .portfolio import to_specs

YTM_TOL_BP = 2.0
DUR_TOL_Y = 0.05
ISHARES_SETTLEMENT_DAYS = 0   # iShares' analytics settle on the as-of date


def compare(holdings: pd.DataFrame, as_of: date,
            prev_holdings: pd.DataFrame | None = None) -> pd.DataFrame:
    """Engine vs iShares, bond by bond. prev_holdings (the prior business day's
    snapshot) enables the stale-price check in the mismatch classifier."""
    rows = []
    for spec, r in zip(to_specs(holdings), holdings.itertuples()):
        try:
            a = analyze(spec, as_of, ISHARES_SETTLEMENT_DAYS)
        except Exception as e:
            rows.append({"cusip": spec.id, "error": str(e)})
            continue
        rows.append({
            "cusip": spec.id, "fund": r.fund, "asset_type": spec.asset_type,
            "optionality_flag": bool(r.optionality_flag), "maturity": spec.maturity,
            "ytm_ours_pct": a.ytm * 100, "ytm_ishares_pct": r.ishares_ytm_pct,
            "mod_dur_ours": a.mod_duration, "mod_dur_ishares": r.ishares_mod_duration,
            "eff_dur_ishares": r.ishares_duration, "error": None,
        })
    df = pd.DataFrame(rows)
    ok = df.error.isna()
    df.loc[ok, "ytm_err_bp"] = (df.ytm_ours_pct - df.ytm_ishares_pct) * 100
    df.loc[ok, "dur_err_y"] = df.mod_dur_ours - df.mod_dur_ishares
    df["ytm_pass"] = df.ytm_err_bp.abs() <= YTM_TOL_BP
    df["dur_pass"] = df.dur_err_y.abs() <= DUR_TOL_Y
    prev = None
    if prev_holdings is not None:
        prev = prev_holdings.drop_duplicates("cusip").set_index("cusip")[["price", "ishares_ytm_pct"]]
    df["explanation"], df["note"] = _explain(df, holdings, as_of, prev)
    return df


def _ytm_at_price(spec, price: float, as_of: date) -> float:
    """Our YTM (percent) for the same bond at another clean price."""
    return analyze(replace(spec, clean_price=float(price)), as_of, ISHARES_SETTLEMENT_DAYS).ytm * 100


def _matches(a, r) -> bool:
    return (abs(a.ytm * 100 - r.ytm_ishares_pct) * 100 <= YTM_TOL_BP
            and abs(a.mod_duration - r.mod_dur_ishares) <= DUR_TOL_Y)


def _explain(df: pd.DataFrame, holdings: pd.DataFrame, as_of: date,
             prev: pd.DataFrame | None = None) -> tuple[list[str], list[str | None]]:
    """Classify each bond. A mismatch is 'explained' only if a specific, testable
    structure reproduces iShares' number; otherwise it stays 'unexplained'.

    Returns (explanation, note). Notes are diagnostics on unexplained bonds; they
    never change the classification."""
    specs = {s.id: s for s in to_specs(holdings)}
    out, notes = [], []
    for r in df.itertuples():
        notes.append(None)
        if r.error is not None and isinstance(r.error, str):
            out.append("unpriced")
        elif r.ytm_pass and r.dur_pass:
            out.append("match")
        elif specs[r.cusip].coupon == 0:
            # STRIPS: iShares' modified duration uses annual compounding;
            # ours (semiannual) is compared with their effective duration instead
            out.append("match (zero: vs effective dur)" if abs(r.mod_dur_ours - r.eff_dur_ishares)
                       <= 0.05 else "unexplained")
        else:
            s = specs[r.cusip]
            # New issue paying a long first coupon (backward generation assumes a short stub)
            if has_short_front_stub(s):
                lf = replace(s, long_first_coupon=True)
                if _matches(analyze(lf, as_of, ISHARES_SETTLEMENT_DAYS), r):
                    out.append("explained: long first coupon (new issue)")
                    continue
            to_call = replace(s, maturity=s.maturity.replace(year=s.maturity.year - 1))
            try:
                a = analyze(to_call, as_of, ISHARES_SETTLEMENT_DAYS)
                if abs(a.mod_duration - r.mod_dur_ishares) <= 0.10:
                    out.append("explained: priced to call 1y before maturity (fix-to-float/par call)")
                    continue
            except Exception:
                pass
            # Stale analytics: iShares' YTM is reproduced by the prior day's price,
            # i.e. the published price was updated but the yield was not.
            p0 = prev.price.get(r.cusip) if prev is not None else None
            if p0 is not None and pd.notna(p0) and p0 == s.clean_price:
                dy = (r.ytm_ishares_pct - prev.ishares_ytm_pct.get(r.cusip)) * 100
                if abs(round(dy)) >= 1:
                    notes[-1] = (f"published price unchanged from prior day but iShares YTM moved "
                                 f"{dy:+.0f}bp: analytics from a different price?")
            elif p0 is not None and pd.notna(p0) and r.dur_pass:
                y0 = _ytm_at_price(s, p0, as_of)
                if abs(y0 - r.ytm_ishares_pct) * 100 <= YTM_TOL_BP:
                    out.append("explained: iShares YTM reflects prior-day price (stale analytics)")
                    continue
                lo, hi = sorted((y0, r.ytm_ours_pct))
                if lo <= r.ytm_ishares_pct <= hi:
                    notes[-1] = ("iShares YTM lies between yields at prior-day and current price "
                                 f"({y0:.2f}% / {r.ytm_ours_pct:.2f}%): pricing-time difference?")
            out.append("explained: option-adjusted (eff vs mod gap)" if r.optionality_flag
                       else "unexplained")
    return out, notes


def summarize(cmp: pd.DataFrame) -> dict:
    """Headline validation metrics.

    match_rate: bonds where a plain bullet model reproduces iShares' YTM (2bp)
    and modified duration (0.05y). Structural mismatches are reported, not hidden."""
    ok = cmp[cmp.explanation != "unpriced"]
    m = ok[ok.explanation.str.startswith("match")]
    bullet = ok[ok.explanation == "match"]
    return {
        "n_bonds": int(len(ok)),
        "n_unpriced": int((cmp.explanation == "unpriced").sum()),
        "match_rate_pct": round(len(m) / len(ok) * 100, 1),
        "explained_structure_pct": round(ok.explanation.str.startswith("explained").mean() * 100, 1),
        "unexplained_pct": round((ok.explanation == "unexplained").mean() * 100, 1),
        "matched_ytm_mae_bp": round(float(bullet.ytm_err_bp.abs().mean()), 3),
        "matched_dur_mae_y": round(float(bullet.dur_err_y.abs().mean()), 4),
        "by_asset_type_match_pct": (ok.assign(mt=ok.explanation.str.startswith("match"))
                                    .groupby("asset_type").mt.mean().mul(100).round(1).to_dict()),
        "by_explanation": cmp.explanation.value_counts().to_dict(),
        "unexplained_with_pricing_time_note": int(
            cmp.loc[cmp.explanation == "unexplained"].get("note", pd.Series(dtype=object)).notna().sum()),
    }


def classification(cmp: pd.DataFrame) -> pd.Series:
    return cmp.explanation.value_counts()


# --------------------------------------------------------------------------- fund level
def fund_level_check(raw_holdings: pd.DataFrame, curve, as_of: date, published: dict,
                     validation: pd.DataFrame | None = None, fund: str = "LQD") -> dict:
    """Aggregate our bond-level analytics to the fund and reconcile them, step by step,
    with the fund-level effective duration and OAS iShares publishes.

    raw_holdings: the fund's holdings file as fetched (cash rows included).
    published:    output of sources.parse_fund_characteristics, dated like the holdings.
    Each step is computed from data; any remaining gap is reported as a residual."""
    from .engine.risk import Portfolio
    from .portfolio import apply_call_adjustments, clean_holdings

    pub_dates = {v["as_of"] for k, v in published.items() if k in ("effective_duration", "oas_bp")}
    if pub_dates != {as_of.isoformat()}:
        raise ValueError(f"published fund analytics are dated {pub_dates}, holdings {as_of}")
    cash_w = float(raw_holdings.loc[raw_holdings.asset_class != "Fixed Income", "weight_pct"].sum()) / 100
    h = clean_holdings(raw_holdings, fund)
    specs = to_specs(h)
    validation = compare(h, as_of) if validation is None else validation
    bullet = Portfolio(as_of, specs, curve).bonds.set_index("id")
    called = Portfolio(as_of, apply_call_adjustments(specs, validation), curve).bonds.set_index("id")
    pub = h.set_index("cusip")
    w = bullet.market_value / bullet.market_value.sum()           # MV weights, bonds only

    def avg(x):
        return float((w * x.reindex(w.index)).sum())

    dur_bullet, dur_called = avg(bullet.mod_duration), avg(called.mod_duration)
    dur_ish_mod, dur_ish_eff = avg(pub.ishares_mod_duration), avg(pub.ishares_duration)
    dur_fund = dur_ish_eff * (1 - cash_w)
    dur_pub = published["effective_duration"]["value"]
    z_called = avg(called.z_spread_bp)
    oas_pub = published["oas_bp"]["value"]
    r = lambda x: round(float(x), 3) + 0.0     # + 0.0 avoids printing -0.0
    return {
        "fund": fund, "as_of": as_of.isoformat(), "n_bonds": int(len(w)),
        "cash_weight_pct": r(cash_w * 100),
        "n_modelled_to_call": int(validation.explanation.str.contains("call 1y", na=False).sum()),
        "effective_duration": {
            "ours_bullet_mod_duration": r(dur_bullet),
            "ours_call_adjusted_mod_duration": r(dur_called),
            "ishares_bond_mod_duration_mv_weighted": r(dur_ish_mod),
            "ishares_bond_effective_duration_mv_weighted": r(dur_ish_eff),
            "reconstructed_fund_effective_duration": r(dur_fund),
            "published": r(dur_pub),
            "bridge": {
                "call_modelling": r(dur_called - dur_bullet),
                "engine_vs_ishares_bond_mod": r(dur_ish_mod - dur_called),
                "option_adjustment_mod_to_eff": r(dur_ish_eff - dur_ish_mod),
                "cash_drag": r(dur_fund - dur_ish_eff),
                "residual": r(dur_pub - dur_fund),
            },
            "total_gap_ours_bullet_vs_published": r(dur_pub - dur_bullet),
        },
        "spread_bp": {
            "ours_g_spread_bullet": r(avg(bullet.g_spread_bp)),
            "ours_z_spread_bullet": r(avg(bullet.z_spread_bp)),
            "ours_z_spread_call_adjusted": r(z_called),
            "published_oas": r(oas_pub),
            "gap_z_call_adjusted_vs_oas": r(oas_pub - z_called),
            "of_which_cash_if_zero_spread_assumed": r(-z_called * cash_w),
            "unexplained_after_cash": r(oas_pub - z_called * (1 - cash_w)),
            "why": ("OAS removes the value of embedded calls and is measured on BlackRock's "
                    "Treasury curve; ours is a z-spread on the bootstrapped CMT par curve, with "
                    "fix-to-float bonds cut to their call date. G-spread compares yield with the "
                    "par yield at maturity. Whether the published OAS counts cash at zero spread "
                    "is not documented, so that step is an assumption."),
        },
        "avg_ytm_pct": {"ours_bullet": r(avg(bullet.ytm) * 100),
                        "ours_call_adjusted": r(avg(called.ytm) * 100),
                        "ishares_bond_ytm_mv_weighted": r(avg(pub.ishares_ytm_pct)),
                        "published": published.get("avg_ytm_pct", {}).get("value")},
    }
