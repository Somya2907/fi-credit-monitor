"""Agent tool layer: pure functions over the engine state, returning JSON-serialisable
dicts in the units the brief uses (key names carry the unit: _usd_mm, _bp, _pct, _x).

The LLM never computes: anything a brief may say (a sum, a change, a ratio) has to be
returned by a tool. `Toolbox.call` runs a tool under the run guards and records the
output in the evidence ledger; the model only sees tools through that path.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
from typing import Literal

import numpy as np
import pandas as pd
import QuantLib as ql
from pydantic import BaseModel, Field, ValidationError

from ..engine.movers import curve_change, top_spread_movers as _movers
from ..engine.relval import relative_value
from ..engine.risk import STANDARD_SCENARIOS, Scenario
from . import calc as _calc
from .ledger import CALC, CalcBudgetReached, EvidenceLedger, GuardStop, RunGuard
from .state import EngineState

TOOL_TIMEOUT_S = 120
MM = 1e6


def _r(x, nd):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


# --------------------------------------------------------------------------- argument schemas
# Docstrings and field descriptions are what the model sees.
class GetPortfolioSummary(BaseModel):
    """Portfolio level and risk on the as-of date: market value, yield, modified duration,
    convexity, DV01 (analytic and full revaluation), CS01, and the same by asset type."""


class GetPnlAttribution(BaseModel):
    """Day-over-day P&L split into roll (carry), curve (CMT par curve move), basis (Treasury
    prices vs CMT), spread (credit) and residual, by full revaluation. Also the corporate
    spread change, the Treasury basis by maturity, and bonds added or removed."""
    by: Literal["total", "asset_type", "sector"] = Field(
        "total", description="'total' for the portfolio only, or also split by asset type or sector")


class TopSpreadMovers(BaseModel):
    """Corporate spread movers (MV-weighted z-spread change in bp, net of the Treasury basis),
    grouped by issuer or sector: the widest and tightest groups, each with its spread P&L
    and how many of its bonds had pricing-time issues in validation (n_data_flags)."""
    by: Literal["issuer", "sector"] = "issuer"
    n: int = Field(5, ge=1, le=10, description="groups to return on each side")


class GetCurveChange(BaseModel):
    """Treasury par curve change by tenor (bp), levels on both days (%), and the change in the
    2s10s and 5s30s slopes (bp)."""


class RunScenario(BaseModel):
    """Full-revaluation P&L of a scenario. Either name a standard scenario, or give rate
    shifts by tenor and/or a spread shock. Rate shifts are interpolated linearly between the
    tenors given and held flat beyond them, so one tenor means a parallel shift."""
    name: Literal["rates +100bp", "rates -100bp", "bear steepener", "bull flattener",
                  "spreads +30%", "risk-off"] | None = Field(None, description="a standard scenario")
    rate_shifts_bp: dict[str, float] | None = Field(
        None, description='Treasury par yield shifts in bp by tenor in years, e.g. {"2": 0, "10": 50}')
    spread_shift_pct: float = Field(0.0, ge=-90, le=300,
                                    description="corporate spreads scaled by (1 + pct/100), e.g. 30 for +30%")
    spread_shift_bp: float = Field(0.0, ge=-500, le=500, description="corporate spreads + this many bp")


class GetHedge(BaseModel):
    """Treasury hedge for the portfolio's rate risk: a single 10y DV01 hedge, and a 2/5/10/30y
    bucket hedge that neutralises key-rate DV01 in each bucket (short face amounts)."""


class GetRelativeValue(BaseModel):
    """Cheap and rich corporate bonds: z-spread vs a robust fit on ln(duration), within each
    peer group. 'issuer' compares a bond with the same issuer's other bonds (credit held
    fixed); 'sector' compares within the sector (no ratings in the data, so mostly credit quality)."""
    peer_group: Literal["issuer", "sector"] = "issuer"
    sector: str | None = Field(None, description="only bonds in this sector, e.g. 'Banking'")
    n: int = Field(5, ge=1, le=10, description="bonds to return on each side")


class GetCreditWatchlist(BaseModel):
    """Issuers among LQD's 40 largest flagged on 10-K fundamentals (debt/EBITDA > 4x,
    EBIT/interest < 3x, or debt/EBITDA up more than 1x year over year), with their spread,
    and the issuers for which fundamentals are not available."""


class GetIssuerFundamentals(BaseModel):
    """10-K fundamentals for one issuer (latest fiscal year, prior year and changes), each with
    its XBRL tag, fiscal period, filing date and accession number."""
    issuer: str = Field(description="ticker (e.g. 'ORCL') or issuer name as other tools return it")


class CalcInput(BaseModel):
    ref: str = Field(pattern=r"^E\d+$", description="evidence id, e.g. 'E2'")
    path: str = Field(min_length=1, max_length=160, description=(
        "key path in that entry's output: dots between keys, [N] for a list item, [*] for every "
        "item, e.g. 'portfolio.curve_usd_mm', 'widest[0].change_bp', 'watchlist[*].issuer', "
        "'tenor_change_bp' (an object counts as the list of its values)"))


class Calc(BaseModel):
    """Arithmetic over numbers already in the evidence, for a figure the brief needs that no
    tool returns: a difference or sum of components, a share of a total, a count. Inputs are
    references to earlier evidence entries, never typed-in numbers. The result is a new
    evidence entry the brief can cite. Allowed: + - * / ( ), abs, min, max, sum, mean, round,
    count (items in a list), count_pos and count_neg (positive or negative numbers in a list),
    and the constants 0, 1, 2, 100, 1000, 1e6, 1e9 for scaling. Units are checked: add only
    like units; x/1e6 turns usd into usd_mm; (a/b)*100 is pct."""
    expression: str = Field(max_length=200, description="e.g. 'curve - basis', 'count_neg(t)', 'spread / total * 100'")
    inputs: dict[str, CalcInput] = Field(min_length=1, max_length=8, description="names used in the expression")
    unit: Literal["usd_mm", "usd", "usd_bn", "bp", "pct", "x", "y", "count"] = Field(
        description="unit of the result; must agree with the inputs")
    label: str = Field(min_length=3, max_length=120, description="what the figure is, in words")


# --------------------------------------------------------------------------- tools
def get_portfolio_summary(st: EngineState) -> dict:
    p = st.portfolio
    s = p.summary()
    ok = p.bonds[p.bonds.error.isna()]
    by = {}
    for t, g in ok.groupby("asset_type"):
        w = g.market_value / g.market_value.sum()
        by[t] = {"n_bonds": int(len(g)), "market_value_usd_mm": _r(g.market_value.sum() / MM, 1),
                 "yield_pct": _r((w * g.ytm).sum() * 100, 2), "mod_duration_y": _r((w * g.mod_duration).sum(), 2),
                 "dv01_usd": _r(g.dv01.sum(), 0)}
    if "dv01_full" not in st.cache:
        st.cache["dv01_full"] = p.parallel_dv01_full_reval()
    return {
        "as_of": s["as_of"], "n_bonds": s["n_bonds"], "n_unpriced": s["n_unpriced"],
        "allocation_usd_mm": {k: _r(v / MM, 0) for k, v in st.allocation.items()},
        "market_value_usd_mm": _r(s["market_value"] / MM, 1), "yield_pct": _r(s["yield_pct"], 2),
        "mod_duration_y": _r(s["mod_duration"], 2), "convexity": _r(s["convexity"], 2),
        "dv01_usd": _r(s["dv01"], 0), "dv01_full_reval_usd": _r(st.cache["dv01_full"], 0),
        "cs01_usd": _r(s["cs01"], 0), "corp_weight_pct": _r(s["corp_weight_pct"], 1),
        "corp_avg_g_spread_bp": _r(s["corp_avg_g_spread_bp"], 1), "by_asset_type": by,
        "notes": "DV01/CS01 are USD per 1bp; full-reval DV01 shifts the par curve and holds z-spreads fixed",
        "data": st.data,
    }


def _components(d: dict) -> dict:
    return {f"{k}_usd_mm": _r(d[k] / MM, 3) for k in ("total", "roll", "curve", "basis", "spread", "residual")}


def get_pnl_attribution(st: EngineState, by: str = "total") -> dict:
    a = st.attribution
    tot = a.totals()
    b = a.bonds[a.bonds.error.isna()]
    corp = b[b.asset_type == "corporate"]
    out = {
        "from": st.prev.isoformat(), "to": st.as_of.isoformat(), "n_bonds_held_both_days": tot["n_bonds"],
        "method": "full revaluation; positions fixed at day-0 face; coupons received included in roll",
        "portfolio": _components(tot),
        "max_abs_residual_per_bond_usd": _r(a.reconciliation()["max_abs_residual_usd"], 4),
        "corp_spread_change_bp": {
            "net_of_treasury_basis": _r(np.average(corp.dz_ex_basis_bp, weights=corp.mv0), 1) if len(corp) else None,
            "vs_cmt": _r(np.average(corp.dz_bp, weights=corp.mv0), 1) if len(corp) else None},
        "treasury_basis_bp_by_maturity_y": {str(k): _r(v, 1) for k, v in (a.basis_curve or {}).items()},
        "added": {"n": int(len(a.added)), "market_value_usd_mm": _r(a.added.market_value.sum() / MM, 3)
                  if len(a.added) else 0.0},
        "removed": {"n": int(len(a.removed)), "market_value_usd_mm": _r(a.removed.market_value.sum() / MM, 3)
                    if len(a.removed) else 0.0},
        "definitions": {"roll": "carry and roll-down on unchanged curve and spread",
                        "curve": "move of the CMT par curve", "basis": "Treasury prices vs CMT, by maturity bucket",
                        "spread": "credit spread change net of the Treasury basis",
                        "residual": "reconciliation: actual change minus the components"},
    }
    if by in ("asset_type", "sector"):
        out[f"by_{by}"] = {k: _components(v) for k, v in a.totals(by).items()}
    return out


def top_spread_movers(st: EngineState, by: str = "issuer", n: int = 5) -> dict:
    m = _movers(st.attribution.bonds, n, by)
    conv = lambda r: {by: r[by], "n_bonds": r["n_bonds"], "z_spread_day0_bp": _r(r["z0_bp"], 1),
                      "z_spread_day1_bp": _r(r["z1_bp"], 1), "change_bp": _r(r["change_bp"], 1),
                      "spread_pnl_usd_mm": _r(r["spread_pnl"] / MM, 3), "n_data_flags": r["n_data_flags"]}
    return {"by": by, "from": st.prev.isoformat(), "to": st.as_of.isoformat(),
            "measure": "MV-weighted z-spread change, net of the Treasury basis",
            "issuer_grouping": "approximate, from holding names" if by == "issuer" else None,
            "widest": [conv(r) for r in m["widest"] if r["change_bp"] > 0],
            "tightest": [conv(r) for r in m["tightest"] if r["change_bp"] < 0]}


def get_curve_change(st: EngineState) -> dict:
    c = curve_change(st.par0, st.par1)
    return {"from": st.prev.isoformat(), "to": st.as_of.isoformat(), "curve": "Treasury CMT par yields",
            "tenor_change_bp": {k: _r(v, 1) for k, v in c["tenor_change_bp"].items()},
            "level_day0_pct": c["level_day0_pct"], "level_day1_pct": c["level_day1_pct"],
            **{k: {kk: _r(vv, 1) for kk, vv in c[k].items()} for k in ("2s10s", "5s30s") if k in c},
            "change_range_bp": {seg: {"covers": r["covers"], "min_bp": _r(r["min_bp"], 1), "max_bp": _r(r["max_bp"], 1)}
                                for seg, r in c["change_range_bp"].items()}}


def run_scenario(st: EngineState, name: str | None = None, rate_shifts_bp: dict | None = None,
                 spread_shift_pct: float = 0.0, spread_shift_bp: float = 0.0) -> dict:
    if name:
        if rate_shifts_bp or spread_shift_pct or spread_shift_bp:
            raise ValueError("give either a standard scenario name or custom shocks, not both")
        sc = next(s for s in STANDARD_SCENARIOS if s.name == name)
    else:
        if not rate_shifts_bp and not spread_shift_pct and not spread_shift_bp:
            raise ValueError("no shock given")
        shifts = {float(k): float(v) for k, v in (rate_shifts_bp or {"10": 0}).items()}
        if any(not 0 < t <= 30 for t in shifts) or any(abs(v) > 500 for v in shifts.values()):
            raise ValueError("tenors must be in (0, 30] years and shifts within ±500bp")
        sc = Scenario("custom", shifts, spread_shift_pct / 100.0, spread_shift_bp)
    r = st.portfolio.run_scenario(sc)
    return {"scenario": sc.name, "description": sc.description or None,
            "shock": {"rate_shifts_bp_by_tenor_y": {f"{k:g}": v for k, v in sc.rate_shifts_bp.items()},
                      "interpolation": "linear between the tenors given, flat beyond",
                      "spread_shift_pct": _r(sc.spread_shift_pct * 100, 1), "spread_shift_bp": sc.spread_shift_bp},
            "method": "full revaluation at fixed z-spreads (corporate spreads shocked as given)",
            "pnl_usd_mm": _r(r["pnl"] / MM, 2), "pnl_of_mv_pct": _r(r["pnl_pct"], 2),
            "pnl_by_asset_type_usd_mm": {k: _r(v / MM, 2) for k, v in r["pnl_by_type"].items()}}


def get_hedge(st: EngineState) -> dict:
    if "krd" not in st.cache:
        st.cache["krd"] = st.portfolio.key_rate_dv01()
    h = st.portfolio.hedge(st.cache["krd"])
    return {"as_of": st.as_of.isoformat(), "instruments": "par Treasuries (short positions)",
            "portfolio_dv01_key_rate_sum_usd": _r(h["portfolio_dv01"], 0),
            "single_10y_short_face_usd_mm": _r(h["single_10y_short_face"] / MM, 1),
            "bucket_short_face_usd_mm": {k: _r(v / MM, 1) for k, v in h["bucket_hedge_short_face"].items()},
            "bucket_dv01_before_usd": {k: _r(v, 0) for k, v in h["bucket_dv01_before"].items()},
            "bucket_dv01_after_usd": {k: _r(v, 0) for k, v in h["residual_bucket_dv01_after"].items()},
            "key_rate_dv01_usd": {f"{k:g}y": _r(v, 0) for k, v in st.cache["krd"].sum().items()}}


def get_relative_value(st: EngineState, peer_group: str = "issuer", sector: str | None = None,
                       n: int = 5) -> dict:
    key = f"rv_{peer_group}"
    if key not in st.cache:
        ok = st.portfolio.bonds[st.portfolio.bonds.error.isna()]
        st.cache[key] = relative_value(ok, exclude_ids=st.unexplained_ids, by=peer_group)
    rv = st.cache[key]
    if sector is not None:
        sectors = sorted(rv.sector.dropna().unique())
        match = [s for s in sectors if s.lower() == sector.lower()]
        if not match:
            raise ValueError(f"unknown sector {sector!r}; sectors with enough bonds: {sectors}")
        rv = rv[rv.sector == match[0]]
    rv = rv.astype({"z": float}) if len(rv) else rv.assign(z=pd.Series(dtype=float))
    row = lambda r: {"id": r.id, "name": r.name, "sector": r.sector, "issuer": r.issuer,
                     "duration_y": _r(r.duration, 2), "z_spread_bp": _r(r.spread_bp, 1),
                     "fitted_bp": _r(r.fitted_bp, 1), "residual_bp": _r(r.residual_bp, 1), "z_score": _r(r.z, 2)}
    return {"as_of": st.as_of.isoformat(), "peer_group": peer_group, "sector": sector,
            "n_bonds": int(len(rv)), "n_cheap": int((rv.flag == "cheap").sum()), "n_rich": int((rv.flag == "rich").sum()),
            "rule": "flag if |residual| > 2 robust SD (SD floored at 5bp); bonds that failed validation excluded",
            "caveat": "vs the same issuer's other bonds: credit quality held fixed" if peer_group == "issuer"
            else "no ratings in the data: sector flags largely reflect credit quality",
            "cheapest": [row(r) for r in rv.nlargest(n, "z").itertuples() if r.flag == "cheap"],
            "richest": [row(r) for r in rv.nsmallest(n, "z").itertuples() if r.flag == "rich"]}


def _credit(st: EngineState) -> dict:
    if not st.credit:
        raise ValueError("not available: credit report not run for this date (python -m fimon.cli credit)")
    return st.credit


def _x(metric: dict | None):
    v = (metric or {}).get("value")
    return _r(v, 2) if isinstance(v, (int, float)) else v


def get_credit_watchlist(st: EngineState) -> dict:
    c = _credit(st)
    rows = []
    for i in c["issuers"]:
        if not i["flags"].get("watchlist"):
            continue
        f = i["fundamentals"]
        m, ch = f["metrics"], f.get("changes", {})
        rows.append({"issuer": i["issuer"], "ticker": i["ticker"], "lqd_weight_pct": _r(i["weight_pct"], 2),
                     "z_spread_bp": _r(i["z_spread_bp"], 0), "fiscal_year_end": f["fiscal_year_end"],
                     "debt_to_ebitda_x": _x(m["debt_to_ebitda"]), "interest_coverage_x": _x(m["interest_coverage"]),
                     "interest_basis": m["interest_expense"].get("basis"),
                     "debt_to_ebitda_change_yoy_x": _x(ch.get("debt_to_ebitda_change")),
                     "rules_hit": [r["rule"] for r in i["flags"]["reasons"]]})
    s = c["summary"]
    return {"as_of": c["as_of"], "universe": f"LQD's {c['top_n']} largest issuers by weight",
            "rules": c["rules"]["watchlist"], "financials": c["rules"]["financials"],
            "source": "SEC XBRL companyfacts, latest 10-K", "watchlist": rows,
            "not_available": s["not_available"]}


def get_issuer_fundamentals(st: EngineState, issuer: str) -> dict:
    c = _credit(st)
    q = issuer.strip().upper()
    hit = [i for i in c["issuers"] if str(i.get("ticker") or "").upper() == q] or \
          [i for i in c["issuers"] if q in i["issuer"].upper()]
    if len(hit) != 1:
        names = [i["issuer"] for i in hit] or "none"
        raise ValueError(f"issuer {issuer!r} matched {names}; covered: LQD's {c['top_n']} largest issuers")
    i = hit[0]
    f = i["fundamentals"]
    base = {"issuer": i["issuer"], "ticker": i["ticker"], "sec_title": i["sec_title"],
            "relationship": i["relationship"], "lqd_weight_pct": _r(i["weight_pct"], 2),
            "z_spread_bp": _r(i["z_spread_bp"], 0), "status": f.get("status"), "flags": i["flags"]}
    if f.get("status") != "ok":
        return base

    def metric(k, v):
        if not isinstance(v.get("value"), (int, float)):
            return {"value": v.get("value")}
        ratio = k in ("debt_to_ebitda", "interest_coverage")
        out = {(f"value_x" if ratio else "value_usd_bn"): _r(v["value"] if ratio else v["value"] / 1e9, 2)}
        return out | {kk: v.get(kk) for kk in ("tag_used", "fiscal_period", "filed", "accession", "basis") if v.get(kk)}

    ch = f.get("changes", {})
    return base | {
        "fiscal_year_end": f["fiscal_year_end"], "prior_fiscal_year_end": f["prior_fiscal_year_end"],
        "metrics": {k: metric(k, v) for k, v in f["metrics"].items() if not k.startswith("cross_check")},
        "prior_metrics": {k: metric(k, v) for k, v in (f.get("prior_metrics") or {}).items()
                          if not k.startswith("cross_check")},
        "changes": {k: _r(v["value"], 2) for k, v in ch.items()},
        "change_units": {k: ("x" if k.endswith("_change") else "%") for k in ch},
    }


def calc(ledger: EvidenceLedger, expression: str, inputs: dict, unit: str, label: str) -> dict:
    """Evaluate `expression` over ledger references (see Calc). Raises CalcError."""
    env, echo, records, signed = {}, [], [], []
    for name, spec in inputs.items():
        if not name.isidentifier() or name in _calc.FUNCS:
            raise _calc.CalcError(f"input name {name!r} must be an identifier other than a function name")
        entry = ledger.get(spec["ref"])
        if entry is None:
            raise _calc.CalcError(f"no evidence entry {spec['ref']}")
        try:
            raw, keys = _calc.resolve(entry["output"], spec["path"])
        except _calc.CalcError as e:
            raise _calc.CalcError(f"{name} = {spec['ref']}.{spec['path']}: {e}") from None
        env[name] = _calc.bind(raw, _calc.ref_unit(entry["output"], keys))
        records.append(_calc.record_labels(entry["output"], spec["path"]))
        signed.append(_calc.is_signed(keys))
        val, u = env[name]
        shown = {"symbol": name, "ref": spec["ref"], "path": spec["path"]}
        if u == _calc.LABEL:
            shown["kind"] = f"list of {len(val)} items"
        else:
            shown[_calc.value_key(u, isinstance(val, list), signed[-1])] = val
        echo.append(shown)
    value, inferred = _calc.evaluate(expression, env)
    _calc.check_unit(inferred, unit)
    if unit == "count":
        value = int(round(value))
    else:
        value = round(value, _calc.DECIMALS[unit])
    # The result belongs to a record (issuer, sector) only if every input is that record's
    # own value; then it carries the record's labels, so the verifier binds it to that name.
    same = records[0] if records[0] and all(r == records[0] for r in records) else {}
    key = _calc.value_key(unit, signed=_calc.result_signed(expression, unit, signed))
    return {"label": label, "expression": expression, **same, key: value, "inputs": echo}


TOOLS = {
    "get_portfolio_summary": (GetPortfolioSummary, get_portfolio_summary),
    "get_pnl_attribution": (GetPnlAttribution, get_pnl_attribution),
    "top_spread_movers": (TopSpreadMovers, top_spread_movers),
    "get_curve_change": (GetCurveChange, get_curve_change),
    "run_scenario": (RunScenario, run_scenario),
    "get_hedge": (GetHedge, get_hedge),
    "get_relative_value": (GetRelativeValue, get_relative_value),
    "get_credit_watchlist": (GetCreditWatchlist, get_credit_watchlist),
    "get_issuer_fundamentals": (GetIssuerFundamentals, get_issuer_fundamentals),
    CALC: (Calc, calc),          # runs on the ledger, not the engine state (Toolbox.call)
}


# --------------------------------------------------------------------------- provenance
ENGINE_SOURCE = "iShares LQD and GOVT holdings with the US Treasury par yield curve, valued by the QuantLib engine"
CURVE_SOURCE = "US Treasury daily par yield curve (CMT)"
CREDIT_SOURCE = "SEC XBRL companyfacts (latest 10-K) for LQD's largest issuers"


def _dates(st: EngineState, d) -> str:
    m = (st.data or {}).get(d.isoformat()) or {}
    h, c = m.get("holdings_as_of"), m.get("curve_date")
    if h and c and h != c:
        return f"holdings {h}, curve {c}"
    return h or c or d.isoformat()


def provenance(st: EngineState, ledger: EvidenceLedger, name: str, args: dict, out: dict) -> dict:
    """Where an entry's numbers come from, and as of when: shown in the brief's evidence index."""
    if name == CALC:
        refs = list(dict.fromkeys(i["ref"] for i in args["inputs"].values()))
        dates = list(dict.fromkeys(e.get("as_of") for r in refs if (e := ledger.get(r)) and e.get("as_of")))
        return {"source": f"computed by calc from {', '.join(refs)}", "as_of": "; ".join(dates) or None}
    span = f"{_dates(st, st.prev)} to {_dates(st, st.as_of)}"
    if name == "get_curve_change":
        return {"source": CURVE_SOURCE, "as_of": span}
    if name in ("get_pnl_attribution", "top_spread_movers"):
        return {"source": ENGINE_SOURCE, "as_of": span}
    if name in ("get_credit_watchlist", "get_issuer_fundamentals"):
        fy = f"; 10-K fiscal year ending {out['fiscal_year_end']}" if out.get("fiscal_year_end") else ""
        return {"source": CREDIT_SOURCE, "as_of": f"LQD weights {(st.credit or {}).get('as_of')}{fy}"}
    return {"source": ENGINE_SOURCE, "as_of": _dates(st, st.as_of)}


def tool_schemas() -> list[dict]:
    """OpenAI-style function schemas (accepted by both LangChain chat model integrations)."""
    out = []
    for name, (schema, _) in TOOLS.items():
        js = schema.model_json_schema()
        js.pop("title", None)
        desc = " ".join((js.pop("description", None) or "").split())
        out.append({"type": "function", "function": {"name": name, "description": desc, "parameters": js}})
    return out


class Toolbox:
    """Runs tools for one brief: guard check, argument validation, timeout, ledger entry."""

    def __init__(self, state: EngineState, ledger: EvidenceLedger, guard: RunGuard,
                 timeout_s: float = TOOL_TIMEOUT_S, tools: dict | None = None):
        self.state, self.ledger, self.guard, self.timeout_s = state, ledger, guard, timeout_s
        self.tools = tools or TOOLS
        self.errors: list[dict] = []
        self._pool = cf.ThreadPoolExecutor(max_workers=1)

    def _run(self, fn, args):
        d = self.state.as_of   # QuantLib's evaluation date is global: pin it to the as-of date
        ql.Settings.instance().evaluationDate = ql.Date(d.day, d.month, d.year)
        return fn(self.state, **args)

    def call(self, name: str, args: dict | None) -> dict:
        """Returns {"evidence_id", "output"} or {"error"}. Raises GuardStop when the
        monitor must stop (budget reached, or a repeated call)."""
        args = args or {}
        try:
            self.guard.before_tool(name, args)      # may raise GuardStop
        except CalcBudgetReached as e:
            return self._error(name, args, str(e))
        if name not in self.tools:
            return self._error(name, args, f"unknown tool; available: {sorted(self.tools)}")
        schema, fn = self.tools[name]
        try:
            parsed = schema.model_validate(args).model_dump(exclude_unset=True)
        except ValidationError as e:
            return self._error(name, args, f"invalid arguments: {e.errors(include_url=False)}")
        if fn is calc:                              # pure arithmetic on the ledger: no thread
            try:
                out = calc(self.ledger, **parsed)
            except _calc.CalcError as e:
                return self._error(name, args, f"calc: {e}")
            return self._record(name, args, out)
        fut = self._pool.submit(self._run, fn, parsed)
        try:
            out = fut.result(timeout=self.timeout_s)
        except cf.TimeoutError:
            # Python cannot kill the worker thread; it finishes in the background and its
            # result is discarded. A fresh worker serves the next call.
            self._pool = cf.ThreadPoolExecutor(max_workers=1)
            return self._error(name, args, f"timed out after {self.timeout_s:g}s")
        except Exception as e:                      # reported to the model and in the run log
            return self._error(name, args, f"{type(e).__name__}: {e}")
        try:
            json.dumps(out, allow_nan=False)        # tools must return plain, valid JSON
        except (TypeError, ValueError) as e:
            return self._error(name, args, f"tool output is not valid JSON: {e}")
        return self._record(name, args, out)

    def _record(self, name, args, out):
        prov = provenance(self.state, self.ledger, name, args, out)
        return {"evidence_id": self.ledger.record(name, args, out, prov), "output": out}

    def _error(self, name, args, msg):
        self.errors.append({"tool": name, "args": args, "error": msg})
        return {"error": msg}

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


__all__ = ["TOOLS", "Toolbox", "tool_schemas", "GuardStop"]
