"""Phase 5 summary: print one table from the saved results in evals/results/. No model calls.

    python -m evals.run_all

To re-run the paid evaluations, use their own modules (each asks for a budget):
    python -m evals.inject --budget 2.0 --seed 11 --out verifier_v2_seed11
    python -m evals.tool_use
    python -m evals.judge score        # after hand-labelling reports/evals/judge_labels.csv
    python -m evals.writer_errors      # free: reads evals/writer_adjudication.json
"""
from __future__ import annotations

import json

from . import RESULTS


def _load(name):
    path = RESULTS / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def rows():
    out = []
    for name, label in [("verifier_v1_seed7", "Verifier, injected errors (dev seed 7)"),
                        ("verifier_v2_seed11", "Verifier, injected errors (held-out seed 11)")]:
        r = _load(name)
        if r:
            types = ", ".join(f"{k} {v['caught']}/{v['n']}" for k, v in sorted(r["by_type"].items()))
            out.append((label, f"{r['errors_caught']}/{r['errors_injected']} caught ({r['catch_rate']:.1%})", types))
            c = r["clean"]
            out.append((f"  false alarms, clean drafts ({name.split('_')[1]})",
                        f"{c['flagged']}/{c['claims']} claims ({c['false_alarm_rate_per_claim']:.2%})",
                        f"{c['briefs_with_any_false_alarm']}/{c['verification_passes']} passes flagged"))
    r = _load("verifier_clean_v3")
    if r:
        c = r["clean"]
        out.append(("Verifier false alarms after fixes (clean v3)",
                    f"{c['flagged']}/{c['claims']} claims ({c['false_alarm_rate_per_claim']:.2%})",
                    f"{c['briefs_with_any_false_alarm']}/{c['verification_passes']} passes flagged"))
    r = _load("tool_use")
    out.append(("Tool use, gold questions",
                f"tools {r['tool_selection_accuracy']:.0%}, args {r['argument_accuracy']:.0%} (n={r['questions']}), "
                f"answers {r['answer_numeric_accuracy']:.0%} of {r['answer_checked']} scored"
                + (f" + {len(r['unscored_answers_checked_by_hand']) - 1} checked by hand" if r.get('unscored_answers_checked_by_hand') else "")
                if r else "not run", f"${r['cost_usd']:.2f}" if r else "needs approval (~$1)"))
    r = _load("judge")
    out.append(("Causal judge vs reference labels",
                f"agreement {r['agreement']:.0%}, kappa {r['cohen_kappa']} (n={r['labeled']})" if r else "not run",
                f"labels by {r.get('labeler', 'human')}" if r else "needs labels in reports/evals/judge_labels.csv"))
    r = _load("writer")
    if r:
        out.append(("Writer first drafts (before verification)",
                    f"{r['first_draft_material_errors']} material + {r['first_draft_errors'] - r['first_draft_material_errors']} minor "
                    f"in {r['first_drafts']} drafts ({r['material_errors_per_100_logged_claims']} material per 100 claims)",
                    ", ".join(f"{k} {v}" for k, v in r["errors_by_type"].items())))
        out.append(("Published briefs (after verification)",
                    f"{r['phase4_published_material_errors']} material + "
                    f"{r['phase4_published_errors'] - r['phase4_published_material_errors']} minor in {r['phase4_published_briefs']} briefs",
                    "Phase 4 verifier; adjudicated by Claude, label disagreements reviewed with Codex; no human review"))
    return out


def main():
    table = rows()
    w = max(len(r[0]) for r in table)
    for name, value, detail in table:
        print(f"{name:<{w}}  {value}" + (f"   [{detail}]" if detail else ""))


if __name__ == "__main__":
    main()
