"""Re-check recorded drafts with the current verifier code. No model calls, no cost.

    python -m evals.recheck                              # reports/evals/runs/*: failures per draft
    python -m evals.recheck --json new.json              # also save every verdict
    python -m evals.recheck --compare old.json new.json  # claims whose verdict changed

Each run record stores the extractor's reading of every claim (field, entity, direction, the
text around the number). Those readings are re-checked against the run's own ledger, so a
verifier change can be tested on real drafts before paying for a live brief. Limits: a live
run's extractor may read a sentence differently; causal judgments, unanchored-quantity flags
and wording-rule findings keep their recorded verdicts; group and range scopes are not
stored in records before 2026-12-15, so for those runs they are re-checked only when the text
names a curve segment; newer records keep the scope each group and range was checked over.

To compare with an older verifier, run this file with PYTHONPATH pointing at a checkout of
that version (missing functions fall back to "no check"), then --compare the two JSON files.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import json
from pathlib import Path

from fimon.verify import verifier as V
from fimon.verify.claims import Claim

RUNS = Path("reports/evals/runs")
NAMES = {f.name for f in dataclasses.fields(Claim)}
KEEP = ("The sentence asserts", "Cost cap", "Invalid or incomplete", "The claim extraction gave",
        "Claim has no evidence", "Unknown evidence", "The writer returned")
_segment_scope = getattr(V, "_segment_scope", lambda claim, segments: None)
_segments = getattr(V, "_segments", lambda outputs: {})
_threshold = getattr(V, "_threshold", lambda claim, evidence: None)


def _kept(c: dict) -> bool:
    if c["kind"] == "causal" or c["reason"].startswith(KEEP) or c["reason"].startswith("'"):
        return True
    return c["kind"] == "direction" and not c.get("entity") and not c.get("field")   # a wording rule


def _claim(c: dict) -> Claim:
    return Claim(**{k: (tuple(v) if isinstance(v, list) else v) for k, v in c.items() if k in NAMES})


def recheck_draft(claims: list[dict], outputs: dict[str, dict]) -> list[tuple[str, str]]:
    """(status, reason) for each recorded claim of one draft, under the current code."""
    evidence = {eid: V._values(o) for eid, o in outputs.items()}
    out = []
    for i, c in enumerate(claims):
        if _kept(c):
            out.append((c["status"], c["reason"]))
            continue
        claim = _claim(c)
        segments = _segments({eid: outputs[eid] for eid in claim.cited_evidence if eid in outputs})
        finding = None
        field = claim.field or ""
        if claim.kind == "numeric" and (t := _threshold(claim, evidence)):
            finding = t
        elif field.startswith("group of"):
            scope = _segment_scope(claim, segments) or c.get("scope")
            finding = V.verify_group(claim, scope, evidence) if scope else None
        elif field.startswith("range"):
            scope = _segment_scope(claim, segments) or c.get("scope")
            j = i + 1 if claim.range_part == "low" else i - 1
            if scope and claim.range_part in ("low", "high") and 0 <= j < len(claims) and claims[j]["text"] == c["text"]:
                low, high = (claim, _claim(claims[j])) if claim.range_part == "low" else (_claim(claims[j]), claim)
                if res := V.verify_range(low, high, scope, evidence):
                    finding = res[0] if claim.range_part == "low" else res[-1]
        else:
            finding = V.verify_claim(claim, evidence)
        out.append((finding.status, finding.reason) if finding else (c["status"], c["reason"]))
    return out


def recheck_run(run: Path) -> list[list[tuple[str, str]]]:
    record = json.loads((run / "brief_run.json").read_text())
    outputs = {e["id"]: e["output"] for e in map(json.loads, (run / "ledger.jsonl").read_text().splitlines())}
    drafts = record.get("history") or [{"claims": record.get("claims", [])}]
    return [recheck_draft(d.get("claims", []), outputs) for d in drafts]


def recheck_all(root: Path = RUNS) -> dict[str, list]:
    return {run.name: recheck_run(run) for run in sorted(root.iterdir()) if (run / "brief_run.json").exists()}


def compare(old: dict, new: dict, root: Path = RUNS) -> list[dict]:
    changed = []
    for run in old.keys() & new.keys():
        record = json.loads((root / run / "brief_run.json").read_text())
        drafts = record.get("history") or [{"claims": record.get("claims", [])}]
        for d, (vo, vn) in enumerate(zip(old[run], new[run])):
            for i, (a, b) in enumerate(zip(vo, vn)):
                if (a[0] == "verified") != (b[0] == "verified"):
                    c = drafts[d]["claims"][i]
                    changed.append({"run": run, "draft": d + 1, "number": c.get("number"), "text": c["text"],
                                    "was": a, "now": b})
    return sorted(changed, key=lambda x: (x["run"], x["draft"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=Path, default=RUNS)
    ap.add_argument("--json", type=Path, help="save every verdict here")
    ap.add_argument("--compare", nargs=2, type=Path, metavar=("OLD", "NEW"))
    args = ap.parse_args(argv)
    if args.compare:
        old, new = (json.loads(p.read_text()) for p in args.compare)
        changes = compare(old, new, args.runs)
        for c in changes:
            print(f"{c['run']} d{c['draft']}: {c['was'][0]} -> {c['now'][0]} | {c['number']} | {c['text'][:100]}")
            print(f"    now: {c['now'][1][:110]}")
        worse = sum(c["now"][0] != "verified" for c in changes)
        print(f"{len(changes)} changed: {len(changes) - worse} fail -> pass, {worse} pass -> fail")
        return
    verdicts = recheck_all(args.runs)
    for run, drafts in verdicts.items():
        print(f"{run}: failures per draft {[collections.Counter(s != 'verified' for s, _ in d)[True] for d in drafts]}")
    if args.json:
        args.json.write_text(json.dumps(verdicts))


if __name__ == "__main__":
    main()
