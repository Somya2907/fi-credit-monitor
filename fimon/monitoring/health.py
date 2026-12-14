"""Run-health footer for a brief, written by code from the run record (never by the LLM)."""
from __future__ import annotations

from datetime import date


def counts(run: dict) -> dict:
    """Operational counts from a brief_run.json record.

    failures: tool errors plus guard stops (budget, call limit, repeats, recursion), i.e. things
    that went wrong while running. Claims the verifier rejected are counted separately."""
    guard = run.get("guard", {})
    claims = run.get("claims", [])
    return {"n_tool_calls": guard.get("n_tool_calls", 0),
            "n_llm_calls": guard.get("n_llm_calls", 0),
            "cost_usd": guard.get("cost_usd", 0.0),
            "latency_s": run.get("latency_s", 0.0),
            "n_failures": len(run.get("tool_errors", [])) + len(guard.get("events", [])),
            "claims_total": len(claims),
            "claims_verified": sum(c.get("status") == "verified" for c in claims),
            "claims_blocked": sum(c.get("status") != "verified" for c in claims)}


def footer(run: dict, data_as_of: date | str, warnings: list[str] = ()) -> str:
    """'Run health: 10 tool calls · $0.42 · 108s · 0 failures · verifier 107/107 · data as of 12/11 close'."""
    c = counts(run)
    d = date.fromisoformat(str(data_as_of))
    parts = [f"{c['n_tool_calls']} tool calls", f"${c['cost_usd']:.2f}", f"{c['latency_s']:.0f}s",
             f"{c['n_failures']} failure{'s' if c['n_failures'] != 1 else ''}",
             f"verifier {c['claims_verified']}/{c['claims_total']}", f"data as of {d:%m/%d} close"]
    if warnings:
        parts.append(f"{len(warnings)} data warning{'s' if len(warnings) != 1 else ''}")
    return "Run health: " + " · ".join(parts)
