"""Engine state the agent tools read from: one day's portfolio and the day-over-day
attribution, built once per run. Tools never compute from anything else."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from ..engine.attribution import Attribution, attribute
from ..engine.bonds import BondSpec
from ..engine.curve import TreasuryCurve
from ..engine.risk import Portfolio


@dataclass
class EngineState:
    as_of: date
    prev: date
    portfolio: Portfolio                 # day-1 positions, priced on the day-1 curve
    attribution: Attribution             # day 0 -> day 1, full revaluation
    par0: dict[float, float]
    par1: dict[float, float]
    allocation: dict[str, float]
    unexplained_ids: set[str] = field(default_factory=set)   # failed validation: kept out of RV
    credit: dict | None = None           # reports/<day>/credit.json, if the credit step ran
    data: dict = field(default_factory=dict)                 # snapshot metadata (curve vs holdings dates)
    cache: dict = field(default_factory=dict)


def build_state(d0: date, specs0: list[BondSpec], par0: dict, d1: date, specs1: list[BondSpec], par1: dict,
                allocation: dict, flagged_ids=(), unexplained_ids=(), credit=None, data=None) -> EngineState:
    att = attribute(d0, specs0, par0, d1, specs1, par1)
    att.bonds["data_flag"] = np.where(att.bonds.id.isin(set(flagged_ids)), "pricing-time (see validation)", None)
    port = Portfolio(d1, specs1, TreasuryCurve(d1, par1))
    return EngineState(d1, d0, port, att, par0, par1, allocation, set(unexplained_ids), credit, data or {})


def load_state(d1: date, d0: date | None = None) -> EngineState:
    """Build the state from saved snapshots (same inputs as `changes` and `risk`)."""
    from .. import cli
    from ..portfolio import DEFAULT_ALLOCATION, apply_call_adjustments, model_portfolio

    d0 = d0 or cli.previous_snapshot(d1)
    if d0 is None:
        raise SystemExit(f"No snapshot before {d1}: the brief needs two days (run fetch --date)")
    (h0, c0), (h1, c1) = cli.load_snapshot(d0), cli.load_snapshot(d1)
    v0, v1 = cli.validation_for(d0, h0), cli.validation_for(d1, h1)
    specs0 = apply_call_adjustments(model_portfolio(h0, DEFAULT_ALLOCATION), v0)
    specs1 = apply_call_adjustments(model_portfolio(h1, DEFAULT_ALLOCATION), v1)
    cp = cli.REPORTS / d1.isoformat() / "credit.json"
    return build_state(d0, specs0, c0.par, d1, specs1, c1.par, DEFAULT_ALLOCATION,
                       flagged_ids=cli.pricing_flagged(v0, v1),
                       unexplained_ids=set(v1.loc[v1.explanation == "unexplained", "cusip"]),
                       credit=json.loads(cp.read_text()) if cp.exists() else None,
                       data=cli.snapshot_meta(d0, d1))
