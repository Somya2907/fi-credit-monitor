"""Issuer credit fundamentals from SEC XBRL companyfacts (10-K fiscal-year values).

Every metric is a dict that carries its provenance:
    {"value", "tag_used", "fiscal_period", "filed", "accession"}
Derived metrics (EBITDA, total debt, ratios) name the formula in tag_used and list
their inputs under "components". When no tag exists for the fiscal year, the metric
is {"value": "not available", "reason", "tags_tried"}: nothing is estimated, and no
value is borrowed from a different year.

Definitions
    fiscal year     the latest full-year (350-380 day) 10-K period of any anchor tag;
                    the prior year is the full-year period ending 330-400 days earlier.
                    Matched on the period end date, not the 'fy' field (which is the
                    filing's year, so comparatives in a 10-K carry the later fy).
    restatements    for a given period, the value from the most recently filed 10-K.
    EBIT            operating income; else pre-tax income + interest expense.
    D&A             a combined D&A tag; else depreciation + amortization of intangibles.
    EBITDA          EBIT + D&A.
    interest        an interest-expense tag; else cash interest paid, labelled as a
                    proxy ("basis": "cash interest paid (proxy)").
    total debt      an explicit total tag; else noncurrent + current, where current is
                    DebtCurrent or the sum of current LTD, short-term borrowings and
                    commercial paper. LongTermDebt (incl. current) is reported as a
                    cross-check. Some filers' short-term borrowings already include
                    current LTD, which can overstate debt by a few percent.
    net debt        total debt - cash and equivalents.
"""
from __future__ import annotations

from datetime import date

from ..data.sources import XBRL_TAGS

NA = "not available"
WATCH_LEVERAGE = 4.0           # debt / EBITDA above this
WATCH_COVERAGE = 3.0           # EBIT / interest below this
WATCH_LEVERAGE_JUMP = 1.0      # debt / EBITDA up by more than this year over year


# --------------------------------------------------------------------------- facts
def _usd(gaap: dict, tag: str) -> list[dict]:
    return gaap.get(tag, {}).get("units", {}).get("USD", [])


def _days(x: dict) -> int | None:
    if not x.get("start"):
        return None
    return (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days


def _is_10k(x: dict) -> bool:
    return str(x.get("form", "")).startswith("10-K")


def fiscal_year_ends(gaap: dict) -> list[str]:
    """Full-year 10-K period ends, newest first."""
    ends = {x["end"] for t in XBRL_TAGS["fy_anchor"] for x in _usd(gaap, t)
            if _is_10k(x) and (_days(x) or 0) in range(350, 381)}
    return sorted(ends, reverse=True)


def prior_year_end(ends: list[str], fye: str) -> str | None:
    d = date.fromisoformat(fye)
    for e in ends:
        if 330 <= (d - date.fromisoformat(e)).days <= 400:
            return e
    return None


def _na(reason: str, tags: list[str]) -> dict:
    return {"value": NA, "reason": reason, "tags_tried": tags}


def pick(gaap: dict, role: str, end: str, kind: str) -> dict:
    """First tag in XBRL_TAGS[role] with a 10-K value for the period ending `end`.
    kind: "duration" (full-year flow) or "instant" (balance at year end)."""
    tags = XBRL_TAGS[role]
    for t in tags:
        c = [x for x in _usd(gaap, t) if x.get("end") == end and _is_10k(x)
             and ((_days(x) or 0) in range(350, 381) if kind == "duration" else not x.get("start"))]
        if c:
            x = max(c, key=lambda x: x.get("filed", ""))
            return {"value": float(x["val"]), "tag_used": t, "fiscal_period": f"FY ending {end}",
                    "filed": x.get("filed"), "accession": x.get("accn"), "form": x.get("form")}
    return _na(f"no 10-K value for FY ending {end}", tags)


def ok(m: dict) -> bool:
    return isinstance(m.get("value"), (int, float))


def derive(value: float, formula: str, parts: list[dict], end: str, **extra) -> dict:
    return {"value": value, "tag_used": formula, "fiscal_period": f"FY ending {end}",
            "filed": max(p["filed"] for p in parts if p.get("filed")),
            "accession": ", ".join(sorted({p["accession"] for p in parts if p.get("accession")})),
            "components": parts, **extra}


# --------------------------------------------------------------------------- metrics
def _interest(g, end):
    m = pick(g, "interest_expense", end, "duration")
    if ok(m):
        return m | {"basis": "interest expense"}
    p = pick(g, "interest_paid_proxy", end, "duration")
    if ok(p):
        return p | {"basis": "cash interest paid (proxy)"}
    return _na(m["reason"], XBRL_TAGS["interest_expense"] + XBRL_TAGS["interest_paid_proxy"])


def _ebit(g, end, interest):
    oi = pick(g, "operating_income", end, "duration")
    if ok(oi):
        return oi | {"basis": "operating income"}
    pti = pick(g, "pretax_income", end, "duration")
    if ok(pti) and ok(interest):
        return derive(pti["value"] + interest["value"], f"{pti['tag_used']} + {interest['tag_used']}",
                      [pti, interest], end, basis="pre-tax income + interest")
    return _na("no operating income, and pre-tax income or interest missing",
               XBRL_TAGS["operating_income"] + XBRL_TAGS["pretax_income"])


def _d_and_a(g, end):
    m = pick(g, "d_and_a", end, "duration")
    if ok(m):
        return m
    dep, amo = pick(g, "depreciation", end, "duration"), pick(g, "amortization", end, "duration")
    if ok(dep):
        parts = [dep] + ([amo] if ok(amo) else [])
        return derive(sum(p["value"] for p in parts), " + ".join(p["tag_used"] for p in parts), parts, end,
                      note=None if ok(amo) else "no amortization-of-intangibles tag: depreciation only")
    return _na(m["reason"], XBRL_TAGS["d_and_a"] + XBRL_TAGS["depreciation"])


def _total_debt(g, end):
    tot = pick(g, "total_debt", end, "instant")
    if ok(tot):
        return tot
    nc = pick(g, "debt_noncurrent", end, "instant")
    cur = pick(g, "debt_current_total", end, "instant")
    if ok(cur):
        cur_parts = [cur]
    else:
        cur_parts = [m for m in (pick(g, r, end, "instant") for r in
                                 ("ltd_current", "short_term_borrowings", "commercial_paper",
                                  "other_short_term_borrowings")) if ok(m)]
    if ok(nc):
        parts = [nc] + cur_parts
    else:
        ltd = pick(g, "ltd_incl_current", end, "instant")
        if not ok(ltd):
            return _na(f"no debt tags for FY ending {end}",
                       XBRL_TAGS["total_debt"] + XBRL_TAGS["debt_noncurrent"] + XBRL_TAGS["ltd_incl_current"])
        # LongTermDebt already includes current maturities: add only short-term borrowings
        parts = [ltd] + [m for m in cur_parts if m["tag_used"] not in XBRL_TAGS["ltd_current"]
                         and m["tag_used"] != "DebtCurrent"]
    return derive(sum(p["value"] for p in parts), " + ".join(p["tag_used"] for p in parts), parts, end)


def _ratio(num: dict, den: dict, formula: str, end: str, positive_den: bool = True) -> dict:
    if not (ok(num) and ok(den)):
        return _na("an input is not available", [])
    if positive_den and den["value"] <= 0:
        return {"value": "not meaningful", "reason": f"{formula.split(' / ')[1]} <= 0",
                "tag_used": formula, "fiscal_period": f"FY ending {end}"}
    return derive(num["value"] / den["value"], formula, [num, den], end)


def metrics_for(gaap: dict, end: str) -> dict:
    interest = _interest(gaap, end)
    ebit = _ebit(gaap, end, interest)
    da = _d_and_a(gaap, end)
    ebitda = (derive(ebit["value"] + da["value"], "EBIT + D&A", [ebit, da], end)
              if ok(ebit) and ok(da) else _na("EBIT or D&A not available", []))
    debt = _total_debt(gaap, end)
    cash = pick(gaap, "cash", end, "instant")
    net_debt = (derive(debt["value"] - cash["value"], "total debt - cash", [debt, cash], end)
                if ok(debt) and ok(cash) else _na("debt or cash not available", []))
    xcheck = pick(gaap, "ltd_incl_current", end, "instant")
    return {
        "total_debt": debt | ({"cross_check_LongTermDebt": xcheck["value"]} if ok(xcheck) and ok(debt) else {}),
        "cash": cash, "net_debt": net_debt,
        "ebit": ebit, "d_and_a": da, "ebitda": ebitda, "interest_expense": interest,
        "debt_to_ebitda": _ratio(debt, ebitda, "total debt / EBITDA", end),
        "interest_coverage": _ratio(ebit, interest, "EBIT / interest", end),
    }


def issuer_fundamentals(facts: dict) -> dict:
    """Latest and prior fiscal year metrics, with year-over-year changes."""
    out = {"entity": facts.get("entityName"), "cik": facts.get("cik")}
    gaap = facts.get("facts", {}).get("us-gaap")
    if not gaap:
        taxonomies = sorted(facts.get("facts", {}))
        return out | {"status": f"{NA}: no us-gaap facts (taxonomies: {', '.join(taxonomies) or 'none'}; "
                                "IFRS filers are not covered)"}
    ends = fiscal_year_ends(gaap)
    if not ends:
        return out | {"status": f"{NA}: no full-year 10-K period in companyfacts"}
    fye = ends[0]
    pye = prior_year_end(ends, fye)
    cur = metrics_for(gaap, fye)
    prior = metrics_for(gaap, pye) if pye else None
    changes = {}
    if prior:
        for k in ("debt_to_ebitda", "interest_coverage"):
            if ok(cur[k]) and ok(prior[k]):
                changes[f"{k}_change"] = {
                    "value": cur[k]["value"] - prior[k]["value"],
                    "derived": f"metrics.{k} - prior_metrics.{k}"}
        for k in ("total_debt", "ebitda", "net_debt"):
            if ok(cur[k]) and ok(prior[k]) and prior[k]["value"]:
                changes[f"{k}_change_pct"] = {
                    "value": (cur[k]["value"] / prior[k]["value"] - 1) * 100,
                    "derived": f"(metrics.{k} / prior_metrics.{k} - 1) * 100"}
    return out | {"status": "ok", "fiscal_year_end": fye, "prior_fiscal_year_end": pye,
                  "metrics": cur, "prior_metrics": prior, "changes": changes,
                  "source": "SEC XBRL companyfacts, 10-K full-year values (latest 10-Q not used)"}


# --------------------------------------------------------------------------- flags
def credit_flags(fund: dict, financial: bool) -> dict:
    """Watchlist if debt/EBITDA > 4x, EBIT/interest < 3x, or debt/EBITDA up > 1x YoY.
    Financial issuers are excluded: debt funds their balance sheet, so EBITDA-based
    leverage and coverage are not meaningful."""
    if financial:
        return {"watchlist": None, "reasons": [],
                "status": "not applicable: financial issuer (banks, brokers, finance companies); "
                          "EBITDA-based leverage and coverage are not meaningful"}
    if fund.get("status") != "ok":
        return {"watchlist": None, "reasons": [], "status": fund.get("status", NA)}
    m, ch = fund["metrics"], fund["changes"]
    reasons, missing = [], []
    lev, cov = m["debt_to_ebitda"], m["interest_coverage"]
    if ok(lev):
        if lev["value"] > WATCH_LEVERAGE:
            reasons.append({"rule": f"debt/EBITDA > {WATCH_LEVERAGE:g}x", "value": lev["value"],
                            "source": "metrics.debt_to_ebitda"})
    elif lev.get("value") == "not meaningful":
        reasons.append({"rule": "EBITDA <= 0", "value": m["ebitda"].get("value"), "source": "metrics.ebitda"})
    else:
        missing.append("debt/EBITDA")
    if ok(cov):
        if cov["value"] < WATCH_COVERAGE:
            reasons.append({"rule": f"EBIT/interest < {WATCH_COVERAGE:g}x", "value": cov["value"],
                            "interest_basis": m["interest_expense"].get("basis"),
                            "source": "metrics.interest_coverage"})
    else:
        missing.append("interest coverage")
    jump = ch.get("debt_to_ebitda_change", {}).get("value")
    if jump is not None and jump > WATCH_LEVERAGE_JUMP:
        reasons.append({"rule": f"debt/EBITDA up > {WATCH_LEVERAGE_JUMP:g}x YoY", "value": jump,
                        "source": "changes.debt_to_ebitda_change"})
    elif jump is None:
        missing.append("YoY leverage change")
    return {"watchlist": bool(reasons), "reasons": reasons,
            "status": "ok" if not missing else f"partial: {', '.join(missing)} not available"}
