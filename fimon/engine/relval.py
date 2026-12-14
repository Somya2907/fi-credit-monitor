"""Relative value: bonds trading wide (cheap) or tight (rich) to their sector's spread curve.

Within each sector, fit z-spread against duration and flag bonds whose residual is
beyond +/- k robust standard deviations.

    fit:      spread = a + b * ln(duration), Huber-weighted least squares (IRLS).
              Credit curves are concave in duration; the log keeps the fit linear
              in its parameters, and Huber weights stop outliers dragging the line.
    scale:    robust sd = 1.4826 * MAD of the residuals, floored at min_sd_bp (5bp):
              tight issuer curves can have a 1-2bp sd, and a few bp is quote noise.
    flag:     residual > +k sd -> "cheap" (wider than peers); < -k sd -> "rich".

Two groupings:
    by="sector"  (default) peers are the bond's sector. The holdings files carry no
                 credit ratings, so on real data these flags largely pick out credit
                 quality: a "cheap" bond is often just lower rated than its peers.
    by="issuer"  peers are the same issuer's other bonds (issuers with >= min_bonds).
                 Credit quality is held fixed, so flags point at the bond itself:
                 a kink in the issuer's curve, a structure, or a stale price.
Treat flags as prompts to look, not as trade signals.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MAD_TO_SD = 1.4826


def huber_fit(x: np.ndarray, y: np.ndarray, c: float = 1.345, iters: int = 50) -> np.ndarray:
    """Coefficients [a, b] of y = a + b*x by Huber IRLS."""
    X = np.column_stack([np.ones_like(x), x])
    beta = np.linalg.lstsq(X, y, rcond=None)[0]
    for _ in range(iters):
        r = y - X @ beta
        s = MAD_TO_SD * np.median(np.abs(r - np.median(r))) or 1e-9
        u = np.abs(r) / (c * s)
        w = np.where(u <= 1, 1.0, 1.0 / u)
        sw = np.sqrt(w)
        new = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)[0]
        if np.allclose(new, beta, atol=1e-8):
            break
        beta = new
    return beta


def relative_value(bonds: pd.DataFrame, spread_col: str = "z_spread_bp", dur_col: str = "mod_duration",
                   k: float = 2.0, min_bonds: int | None = None, exclude_ids=(),
                   by: str = "sector", min_sd_bp: float = 5.0) -> pd.DataFrame:
    """One row per corporate bond in a peer group with at least `min_bonds` bonds
    (default 20 for sectors, 5 for issuers).

    bonds: engine output with id, name, sector, asset_type and the two columns named.
    exclude_ids: bonds whose analytics failed validation; left out of fits and flags."""
    from .movers import issuer_key
    if by not in ("sector", "issuer"):
        raise ValueError("by must be 'sector' or 'issuer'")
    min_bonds = min_bonds or (20 if by == "sector" else 5)
    c = bonds[(bonds.asset_type == "corporate") & bonds[spread_col].notna()
              & (bonds[dur_col] > 0.05) & ~bonds.id.isin(set(exclude_ids))].copy()
    c["issuer"] = c.name.map(issuer_key)
    out = []
    for peer, g in c.groupby(by):
        if len(g) < min_bonds:
            continue
        x, y = np.log(g[dur_col].to_numpy(float)), g[spread_col].to_numpy(float)
        a, b = huber_fit(x, y)
        fitted = a + b * x
        resid = y - fitted
        sd = max(MAD_TO_SD * np.median(np.abs(resid - np.median(resid))), min_sd_bp)
        z = resid / sd
        out.append(pd.DataFrame({
            "id": g.id.values, "name": g.name.values, "sector": g.sector.values,
            "issuer": g.issuer.values, "peer_group": peer,
            "duration": g[dur_col].values, "spread_bp": y, "fitted_bp": fitted,
            "residual_bp": resid, "robust_sd_bp": sd, "z": z,
            "flag": np.where(z > k, "cheap", np.where(z < -k, "rich", "")),
        }))
    cols = ["id", "name", "sector", "issuer", "peer_group", "duration", "spread_bp", "fitted_bp", "residual_bp",
            "robust_sd_bp", "z", "flag"]
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=cols)
