"""SQLite run log: one row per brief run, for cost, latency, failure and verifier trends.

    python -m fimon.cli runlog            # import any brief_run.json not yet logged, print the log
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .health import counts

COLUMNS = {
    "run_id": "TEXT PRIMARY KEY", "run_at": "TEXT", "date": "TEXT", "prev": "TEXT", "status": "TEXT",
    "model": "TEXT", "verifier_model": "TEXT", "tokens_in": "INTEGER", "tokens_out": "INTEGER",
    "cache_read": "INTEGER", "cost_usd": "REAL", "latency_s": "REAL", "n_tool_calls": "INTEGER",
    "n_llm_calls": "INTEGER", "n_failures": "INTEGER", "revisions": "INTEGER", "claims_total": "INTEGER",
    "claims_verified": "INTEGER", "claims_blocked": "INTEGER", "data_as_of": "TEXT",
    "data_warnings": "INTEGER", "source": "TEXT",
}


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE IF NOT EXISTS runs ({', '.join(f'{k} {v}' for k, v in COLUMNS.items())})")
    return con


def row(run: dict, source: str = "", run_at: str | None = None) -> dict:
    guard = run.get("guard", {})
    data = run.get("data_check", {})
    return {"run_id": run["run_id"], "run_at": run.get("run_at") or run_at, "date": run.get("date"),
            "prev": run.get("prev"), "status": run.get("status"), "model": run.get("model"),
            "verifier_model": run.get("verifier_model"), "tokens_in": guard.get("tokens_in"),
            "tokens_out": guard.get("tokens_out"), "cache_read": guard.get("cache_read"),
            "revisions": run.get("revisions"), "data_as_of": data.get("as_of") or run.get("date"),
            "data_warnings": len(data.get("warnings", [])) if data else None, "source": source,
            **{k: v for k, v in counts(run).items() if k in COLUMNS}}


def record(con: sqlite3.Connection, run: dict, source: str = "", run_at: str | None = None) -> None:
    r = row(run, source, run_at)
    con.execute(f"INSERT OR REPLACE INTO runs ({', '.join(r)}) VALUES ({', '.join('?' for _ in r)})", list(r.values()))
    con.commit()


def import_runs(con: sqlite3.Connection, files) -> int:
    """Log brief_run.json files not logged yet (by run_id). Returns how many were added."""
    known = {r[0] for r in con.execute("SELECT run_id FROM runs")}
    added = 0
    for f in sorted(files):
        run = json.loads(Path(f).read_text())
        if run.get("run_id") and run["run_id"] not in known:
            record(con, run, source=str(Path(f).parent), run_at=_started(Path(f)))
            known.add(run["run_id"])
            added += 1
    return added


def _started(run_file: Path) -> str:
    """When an older run started: its first ledger timestamp, else the file's modification time
    (which is the copy time for runs archived under reports/evals/runs/)."""
    ledger = run_file.parent / "ledger.jsonl"
    if ledger.exists():
        for line in ledger.read_text().splitlines():
            if line.strip() and (ts := json.loads(line).get("timestamp") or json.loads(line).get("ts")):
                return str(ts)
    return datetime.fromtimestamp(run_file.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def summary(con: sqlite3.Connection) -> dict:
    rows = [dict(zip(COLUMNS, r)) for r in con.execute(f"SELECT {', '.join(COLUMNS)} FROM runs")]
    if not rows:
        return {"runs": 0}
    pct = lambda key, q: round(float(np.percentile([r[key] for r in rows if r[key] is not None], q)), 2)
    total = sum(r["claims_total"] or 0 for r in rows)
    return {"runs": len(rows),
            "published": sum(r["status"] == "published" for r in rows),
            "blocked": sum(r["status"] == "blocked" for r in rows),
            "other": sum(r["status"] not in ("published", "blocked") for r in rows),
            "cost_usd_total": round(sum(r["cost_usd"] or 0 for r in rows), 2),
            "cost_usd_p50": pct("cost_usd", 50), "cost_usd_p95": pct("cost_usd", 95),
            "latency_s_p50": pct("latency_s", 50), "latency_s_p95": pct("latency_s", 95),
            "failures": sum(r["n_failures"] or 0 for r in rows),
            "verifier_pass_rate": round(sum(r["claims_verified"] or 0 for r in rows) / total, 3) if total else None}


def table(con: sqlite3.Connection) -> str:
    cols = ["run_at", "date", "status", "cost_usd", "latency_s", "n_tool_calls", "n_failures",
            "revisions", "claims_verified", "claims_total"]
    rows = list(con.execute(f"SELECT {', '.join(cols)} FROM runs ORDER BY run_at"))
    rows = [(str(r[0])[:16].replace("T", " "), *r[1:]) for r in rows]      # UTC, to the minute
    fmt = lambda v: f"{v:.2f}" if isinstance(v, float) else str(v)
    widths = [max(len(c), *(len(fmt(r[i])) for r in rows)) for i, c in enumerate(cols)] if rows else [len(c) for c in cols]
    cols[0] = "run_at (UTC)"
    widths[0] = max(widths[0], len(cols[0]))
    lines = ["  ".join(c.ljust(w) for c, w in zip(cols, widths))]
    lines += ["  ".join(fmt(v).ljust(w) for v, w in zip(r, widths)) for r in rows]
    return "\n".join(lines)
