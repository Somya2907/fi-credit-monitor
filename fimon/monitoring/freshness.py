"""Data-freshness guard: say when the inputs don't line up, rather than silently using them.

Checks the snapshot metadata written by `fetch` (holdings date, curve date) for both days of a
brief, how old the data is when the brief runs, how many business days the changes span, and
whether credit fundamentals exist. Business days are Monday to Friday; US holidays are not
modelled, so a holiday can add one day to the counts.
"""
from __future__ import annotations

from datetime import date

import numpy as np


def business_days(start: date, end: date) -> int:
    """Business days from start up to end (start counts, end doesn't): Fri -> Mon is 1."""
    return int(np.busday_count(start, end)) if end > start else 0


def check(meta: dict[str, dict], as_of: date, prev: date | None, run_on: date,
          credit_available: bool = True, max_age_bd: int = 1) -> list[str]:
    """Warnings, in plain words, for anything about the inputs a reader should know."""
    out = []
    for day in [d for d in (prev, as_of) if d is not None]:
        m = meta.get(day.isoformat())
        if not m:
            out.append(f"{day}: no snapshot metadata, so the holdings and curve dates can't be checked")
            continue
        holdings, curve = m.get("holdings_as_of"), m.get("curve_date")
        if holdings and holdings != day.isoformat():
            out.append(f"{day}: the snapshot holds holdings as of {holdings}")
        if holdings and curve and holdings != curve:
            out.append(f"{day}: Treasury curve dated {curve} but holdings dated {holdings}")
    age = business_days(as_of, run_on)
    if age > max_age_bd:
        out.append(f"data is {age} business days old (as of {as_of} close, brief run on {run_on})")
    if prev is not None and (span := business_days(prev, as_of)) > 1:
        out.append(f"changes span {span} business days ({prev} to {as_of}), not one")
    if not credit_available:
        out.append(f"credit fundamentals were not computed for {as_of} (run `python -m fimon.cli credit`)")
    return out
