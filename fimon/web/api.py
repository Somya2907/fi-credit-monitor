"""Read-only data API for the local dashboard. Every number comes from files the engine, the
credit pipeline or the verified brief already wrote under reports/; nothing is computed here
except selection and formatting (no model calls, no new analytics).

Each function takes the reports directory, so tests can point it at a temporary folder."""
from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from pathlib import Path

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def clean(obj):
    """JSON-safe copy: NaN and ±inf become None (browsers reject them in JSON)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    return obj


def _json(path: Path):
    if not path.exists():
        return None
    # pandas wrote some files with bare NaN, which json accepts and clean() removes
    return clean(json.loads(path.read_text()))


def _day_dir(reports: Path, date: str) -> Path:
    if not DATE.match(date or ""):
        raise ValueError(f"bad date: {date!r}")
    return reports / date


def dates(reports: Path) -> list[dict]:
    """Report dates, newest first, with the outputs each one has."""
    out = []
    for d in sorted((p for p in reports.iterdir() if p.is_dir() and DATE.match(p.name)), reverse=True):
        has = {k: (d / f).exists() for k, f in [
            ("validation", "validation_summary.json"), ("risk", "risk_report.json"),
            ("changes", "changes.json"), ("credit", "credit.json"), ("brief", "brief.md"),
            ("brief_blocked", "brief_blocked.md"), ("run", "brief_run.json")]}
        if any(has.values()):
            out.append({"date": d.name, "has": has})
    return out


def fund_check(reports: Path, date: str):
    """Latest fund-level check dated on or before `date` (iShares fund analytics run one
    business day behind holdings, so the check usually lives in the previous day's folder)."""
    for d in sorted((p for p in reports.iterdir() if p.is_dir() and DATE.match(p.name)), reverse=True):
        if d.name <= date and (d / "fund_level_check.json").exists():
            return _json(d / "fund_level_check.json")
    return None


def unexplained(reports: Path, date: str) -> list[dict]:
    path = _day_dir(reports, date) / "validation_detail.csv"
    if not path.exists():
        return []
    with path.open() as f:
        rows = [r for r in csv.DictReader(f) if r.get("explanation") == "unexplained"]
    keep = ["cusip", "fund", "asset_type", "maturity", "ytm_ours_pct", "ytm_ishares_pct", "ytm_err_bp",
            "mod_dur_ours", "mod_dur_ishares", "dur_err_y", "note"]
    return [{k: r.get(k) for k in keep} for r in rows]


def day(reports: Path, date: str) -> dict:
    """Everything the engine wrote for one date."""
    d = _day_dir(reports, date)
    if not d.is_dir():
        raise FileNotFoundError(date)
    out = {"date": date,
           "validation": _json(d / "validation_summary.json"),
           "risk": _json(d / "risk_report.json"),
           "changes": _json(d / "changes.json"),
           "credit": _json(d / "credit.json"),
           "fund_check": fund_check(reports, date),
           "unexplained": unexplained(reports, date)}
    run = _json(d / "brief_run.json")
    out["brief_status"] = run_card(run) if run else None
    return out


def run_card(run: dict) -> dict:
    """Headline facts of one brief run, from its run record."""
    claims = run.get("claims") or []
    g = run.get("guard") or {}
    return {"run_id": run.get("run_id"), "status": run.get("status"), "stop_reason": run.get("stop_reason"),
            "date": run.get("date"), "prev": run.get("prev"), "run_at": run.get("run_at"),
            "model": run.get("model"), "verifier_model": run.get("verifier_model"),
            "claims_total": len(claims), "claims_verified": sum(c.get("status") == "verified" for c in claims),
            "revisions": run.get("revisions"), "cost_usd": g.get("cost_usd"), "cost_cap_usd": g.get("cost_cap_usd"),
            "latency_s": run.get("latency_s"), "n_tool_calls": g.get("n_tool_calls"),
            "n_llm_calls": g.get("n_llm_calls"), "tool_errors": len(run.get("tool_errors") or []),
            "data_warnings": (run.get("data_check") or {}).get("warnings") or [],
            "tracing": (run.get("tracing") or {}).get("enabled")}


def anchor_spans(md: str, claims: list[dict]) -> list[dict]:
    """Character spans in the brief markdown for each numeric claim, so the page can mark the
    exact number the verifier checked. A claim's sentence is found verbatim in the markdown.
    When its number occurs more than once there, the verifier's own parser is re-run on the
    sentence: the claim is the n-th anchor with that number (matched on the parser's `before`
    context), so it is marked at the n-th occurrence. Claims that can't be placed are left out
    of the spans (they are still listed)."""
    from ..verify.claims import extract_numbers
    spans: dict[tuple[int, int], dict] = {}
    seen: dict[tuple[str, str], int] = {}
    for i, c in enumerate(claims):
        num, sent = c.get("number"), (c.get("text") or "").strip()
        if not num or not sent:
            continue
        start = md.find(sent)
        if start < 0:
            continue
        hits = [m.start() for m in re.finditer(rf"(?<![\w.$]){re.escape(num)}(?!\w)", sent)]
        if not hits:
            continue
        if "before" in c:
            same = [a for a in extract_numbers(sent) if a.number == num]
            n = next((k for k, a in enumerate(same) if a.before == c["before"]), 0)
        else:      # older run records have no `before`: claims come in text order
            n = seen.get((sent, num), 0)
            seen[(sent, num)] = n + 1
        pick = hits[n] if n < len(hits) else hits[0]
        key = (start + pick, start + pick + len(num))
        span = spans.setdefault(key, {"start": key[0], "end": key[1], "claims": []})
        span["claims"].append(i)
    return sorted(spans.values(), key=lambda s: s["start"])


def brief(reports: Path, date: str) -> dict | None:
    """The brief (published or blocked), its claim verdicts, revision history and evidence ledger."""
    d = _day_dir(reports, date)
    md_path = next((p for p in (d / "brief.md", d / "brief_blocked.md") if p.exists()), None)
    run = _json(d / "brief_run.json")
    if md_path is None and run is None:
        return None
    md = md_path.read_text() if md_path else ""
    claims = (run or {}).get("claims") or []
    ledger = []
    if (d / "ledger.jsonl").exists():
        ledger = [clean(json.loads(line)) for line in (d / "ledger.jsonl").read_text().splitlines() if line.strip()]
    history = [{"failures": h.get("failures") or [], "n_claims": len(h.get("claims") or []),
                "n_verified": sum(c.get("status") == "verified" for c in h.get("claims") or [])}
               for h in (run or {}).get("history") or []]
    return {"date": date, "file": md_path.name if md_path else None, "markdown": md,
            "card": run_card(run) if run else None, "claims": claims,
            "spans": anchor_spans(md, claims), "failures": (run or {}).get("failures") or [],
            "history": history, "ledger": ledger,
            "guard_events": ((run or {}).get("guard") or {}).get("events") or []}


def runs(db: Path) -> dict:
    """The SQLite run log: every logged brief run and the summary statistics."""
    from ..monitoring import runlog
    if not db.exists():
        return {"rows": [], "summary": {"runs": 0}}
    with sqlite3.connect(db) as con:
        cols = list(runlog.COLUMNS)
        rows = [dict(zip(cols, r)) for r in con.execute(f"SELECT {', '.join(cols)} FROM runs ORDER BY run_at")]
        return clean({"rows": rows, "summary": runlog.summary(con)})


def evals() -> dict:
    """The evaluation table (same rows as `python -m evals.run_all`) and the raw result files."""
    from evals import RESULTS, run_all
    raw = {p.stem: _json(p) for p in sorted(RESULTS.glob("*.json"))}
    return {"table": [{"name": n.strip(), "indent": n.startswith(" "), "value": v, "detail": dt}
                      for n, v, dt in run_all.rows()],
            "results": raw}
