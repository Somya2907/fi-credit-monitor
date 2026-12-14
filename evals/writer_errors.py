"""5.4 Writer's raw error rate before verification vs errors in what was published.

Reads evals/writer_adjudication.json (first-draft errors, adjudicated from the run logs) and,
when present, the run logs in reports/evals/runs/ for claim counts. No model calls.

    python -m evals.writer_errors
"""
from __future__ import annotations

import json
from collections import Counter

from . import PRIVATE, RESULTS, ROOT


def main():
    adj = json.loads((ROOT / "writer_adjudication.json").read_text())
    runs = adj["runs"]
    claims = {}
    for run in runs:
        path = PRIVATE / "runs" / run["run"] / "brief_run.json"
        if path.exists():
            history = json.loads(path.read_text()).get("history") or []
            if history and len(history[0].get("claims", [])) > 1:
                claims[run["run"]] = len(history[0]["claims"])
    errors = [e for run in runs for e in run["errors"]]
    material = [e for e in errors if e.get("severity", "material") == "material"]
    count = lambda rs, key, sev=None: sum(sum(1 for e in r.get(key, []) if sev is None or e.get("severity", "material") == sev) for r in rs)
    published = [r for r in runs if r["status"] == "published"]
    phase4_published = [r for r in published if r["verifier"].startswith("Phase 4")]
    summary = {
        "first_drafts": len(runs),
        "first_draft_errors": len(errors),
        "first_draft_material_errors": len(material),
        "errors_per_first_draft": round(len(errors) / len(runs), 2),
        "material_errors_per_first_draft": round(len(material) / len(runs), 2),
        "first_drafts_with_any_error": sum(bool(r["errors"]) for r in runs),
        "first_drafts_with_material_error": sum(count([r], "errors", "material") > 0 for r in runs),
        "errors_by_type": dict(Counter(e["type"] for e in errors)),
        "first_draft_claims_logged": sum(claims.values()) or None,
        "errors_per_100_logged_claims": round(100 * count([r for r in runs if r["run"] in claims], "errors")
                                              / sum(claims.values()), 2) if claims else None,
        "material_errors_per_100_logged_claims": round(100 * count([r for r in runs if r["run"] in claims], "errors", "material")
                                                       / sum(claims.values()), 2) if claims else None,
        "published_briefs": len(published),
        "published_errors": count(published, "published_errors"),
        "published_material_errors": count(published, "published_errors", "material"),
        "phase4_published_briefs": len(phase4_published),
        "phase4_published_errors": count(phase4_published, "published_errors"),
        "phase4_published_material_errors": count(phase4_published, "published_errors", "material"),
        "blocked_briefs": sum(r["status"] == "blocked" for r in runs),
        "adjudication": adj["note"],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "writer.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    return summary


if __name__ == "__main__":
    main()
