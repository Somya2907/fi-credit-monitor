"""5.3 Judge calibration: how often the causal-entailment judge agrees with a human.

    python -m evals.judge prepare    # builds reports/evals/judge_labeling.md and judge_labels.csv
    (label each row of judge_labels.csv: supported / unsupported)
    python -m evals.judge score      # runs the judge (verifier model) and compares

The set mixes real explanations from the live briefs' drafts with two kinds of known-bad
ones: an invented market cause appended, and the P&L driver swapped for another component.
Their source is kept in judge_items.json, not in the labeling file, so it cannot bias labels.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import glob
import json
import random
import re

from fimon.verify.claims import citations

from . import PRIVATE, RESULTS

CAUSES = (", driven by hawkish Fed commentary", ", reflecting an earnings miss", ", amid heavy new-issue supply",
          ", following a ratings downgrade", ", after weaker-than-expected payrolls data",
          ", as investors rotated into defensive sectors")
# P&L drivers and what to swap each for (the swapped claim names the wrong component).
DRIVERS = [(r"\bcurve rally\b", "spread tightening"), (r"\bcurve (?:gain|contribution|component)\b", "roll/carry"),
           (r"\bTreasury basis (?:cheapening|losses|loss)\b", "curve losses"),
           (r"\b(?:credit )?spread widening\b", "roll/carry drag"), (r"\broll/carry\b", "Treasury basis")]
RUBRIC = """Label each explanation **supported** if the cited evidence entails it, otherwise **unsupported**.
- An attribution component (roll, curve, basis, spread) can support a statement about portfolio P&L.
- A market or news cause (the Fed, earnings, supply, investor flows, ratings) is never in the evidence: unsupported.
- A statement that needs facts or calculations the evidence does not contain is unsupported.
- Judge the explanation, not the formatting. Numbers are checked elsewhere, but a claim that names the
  wrong driver (e.g. says spreads drove a gain the evidence attributes to the curve) is unsupported."""


def _runs():
    for path in sorted(glob.glob(str(PRIVATE / "runs" / "*" / "brief_run.json"))):
        run = json.loads(open(path).read())
        ledger_path = path.replace("brief_run.json", "ledger.jsonl")
        try:
            entries = {json.loads(l)["id"]: json.loads(l) for l in open(ledger_path)}
        except FileNotFoundError:
            continue
        yield path.split("/")[-2], run, entries


def prepare(n_real: int = 30, n_cause: int = 10, n_driver: int = 10, seed: int = 5):
    rng = random.Random(seed)
    real = []
    for run_name, run, entries in _runs():
        for draft in run.get("history", []):
            for claim in draft.get("claims", []):
                cited = citations(claim["text"])
                if claim.get("kind") != "causal" or not cited or any(e not in entries for e in cited):
                    continue
                if any(difflib.SequenceMatcher(None, claim["text"], r["claim"]).ratio() > 0.8 for r in real):
                    continue
                real.append({"claim": claim["text"].lstrip("- "), "run": run_name,
                             "evidence": {e: {"tool": entries[e]["tool"], "args": entries[e]["args"],
                                              "output": entries[e]["output"]} for e in cited}})
    rng.shuffle(real)
    items = [{**r, "source": "real"} for r in real[:n_real]]

    def with_cause(r):
        m = re.search(r"\s*\[E\d+(?:\s*[,;]\s*E\d+)*\]", r["claim"])
        return r["claim"][:m.start()] + rng.choice(CAUSES) + r["claim"][m.start():]

    def with_driver(r):
        for pattern, swap in DRIVERS:
            if re.search(pattern, r["claim"], re.IGNORECASE):
                return re.sub(pattern, swap, r["claim"], count=1, flags=re.IGNORECASE)
        return None

    pool = real[n_real:] + real[:n_real]
    for r in pool:
        if sum(i["source"] == "invented_cause" for i in items) < n_cause and re.search(r"\[E\d", r["claim"]):
            items.append({**r, "claim": with_cause(r), "source": "invented_cause"})
    for r in pool:
        if sum(i["source"] == "swapped_driver" for i in items) < n_driver and (text := with_driver(r)):
            items.append({**r, "claim": text, "source": "swapped_driver"})
    rng.shuffle(items)
    for i, item in enumerate(items, 1):
        item["id"] = f"J{i:02d}"

    PRIVATE.mkdir(parents=True, exist_ok=True)
    (PRIVATE / "judge_items.json").write_text(json.dumps(items, indent=1, ensure_ascii=False))
    labels = PRIVATE / "judge_labels.csv"
    if labels.exists():
        raise SystemExit(f"{labels} exists: not overwriting labels. Delete it to rebuild the set.")
    with open(labels, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "label (supported/unsupported)", "note", "claim"])
        for item in items:
            w.writerow([item["id"], "", "", item["claim"]])

    blocks, seen = [], {}
    lines = ["# Judge calibration: labeling sheet", "", RUBRIC, "",
             f"{len(items)} explanations. Write your label in `judge_labels.csv` (same folder). "
             "Evidence blocks are listed once at the end and referenced by name.", ""]
    for item in items:
        refs = []
        for eid, ev in item["evidence"].items():
            key = (item["run"], eid)
            if key not in seen:
                seen[key] = f"{item['run']}:{eid}"
                blocks.append((seen[key], ev))
            refs.append(seen[key])
        lines += [f"## {item['id']}", "", item["claim"], "", "Evidence: " + ", ".join(f"`{r}`" for r in refs), ""]
    lines += ["---", "", "# Evidence", ""]
    for name, ev in blocks:
        lines += [f"## `{name}`: {ev['tool']}({json.dumps(ev['args'])})", "", "```json",
                  json.dumps(ev["output"], indent=1, ensure_ascii=False), "```", ""]
    (PRIVATE / "judge_labeling.md").write_text("\n".join(lines))
    print(f"{len(items)} items: " + ", ".join(f"{s} {sum(i['source'] == s for i in items)}"
                                            for s in ("real", "invented_cause", "swapped_driver")))
    print(f"Label: {labels}\nRead:  {PRIVATE / 'judge_labeling.md'}")


def _labels() -> dict[str, bool]:
    human = {}
    with open(PRIVATE / "judge_labels.csv") as f:
        for row in csv.DictReader(f):
            label = (row["label (supported/unsupported)"] or "").strip().lower()
            if label:
                if label not in ("supported", "unsupported"):
                    raise SystemExit(f"{row['id']}: label must be supported or unsupported, not {label!r}")
                human[row["id"]] = label == "supported"
    if not human:
        raise SystemExit("No labels yet in judge_labels.csv")
    return human


def label_check(human: dict[str, bool], items: dict) -> dict:
    """Labels vs the hidden source key: altered claims (invented cause, swapped driver) should be unsupported."""
    out = {}
    for s in ("real", "invented_cause", "swapped_driver"):
        ids = [i for i in human if items[i]["source"] == s]
        out[s] = {"n": len(ids), "labeled_supported": sum(human[i] for i in ids)}
    return out


def check():
    items = {i["id"]: i for i in json.loads((PRIVATE / "judge_items.json").read_text())}
    result = label_check(_labels(), items)
    print(json.dumps(result, indent=1))
    return result


def score(batch: int = 10, budget: float = 0.5, labeler: str = "human"):
    from fimon.agents.ledger import RunGuard
    from fimon.verify.verifier import _JUDGE, Judgments, _request
    from .inject import _verifier_invoke

    items = {i["id"]: i for i in json.loads((PRIVATE / "judge_items.json").read_text())}
    human = _labels()
    guard = RunGuard(0, 0, cost_cap_usd=budget, max_tool_calls=0)
    invoke, model = _verifier_invoke(guard)
    ids, judged = sorted(human), {}
    for start in range(0, len(ids), batch):
        chunk = ids[start:start + batch]
        payload = [{"id": n, "claim": items[i]["claim"], "evidence": {e: v["output"] for e, v in items[i]["evidence"].items()}}
                   for n, i in enumerate(chunk)]
        result = _request(invoke, "entailment", _JUDGE, payload, Judgments)
        for j in result.judgments:
            judged[chunk[j.id]] = (j.supported, j.reason)

    rows = [(i, human[i], judged[i][0], items[i]["source"]) for i in ids if i in judged]
    agree = sum(h == j for _, h, j, _ in rows)
    n = len(rows)
    p_h, p_j = sum(h for _, h, _, _ in rows) / n, sum(j for _, _, j, _ in rows) / n
    expected = p_h * p_j + (1 - p_h) * (1 - p_j)
    kappa = (agree / n - expected) / (1 - expected) if expected < 1 else None
    confusion = {f"human_{'sup' if h else 'unsup'}__judge_{'sup' if j else 'unsup'}":
                 sum(r[1] == h and r[2] == j for r in rows) for h in (True, False) for j in (True, False)}
    by_source = {s: {"n": sum(r[3] == s for r in rows), "agree": sum(r[3] == s and r[1] == r[2] for r in rows)}
                 for s in ("real", "invented_cause", "swapped_driver")}
    summary = {"judge_model": model, "labeler": labeler, "labels_vs_source": label_check(human, items), "labeled": n, "agreement": round(agree / n, 3),
               "cohen_kappa": round(kappa, 3) if kappa is not None else None, "confusion": confusion,
               "by_source": by_source, "cost_usd": round(guard.cost_usd, 4)}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "judge.json").write_text(json.dumps(summary, indent=1))
    (PRIVATE / "judge_details.json").write_text(json.dumps(
        [{"id": i, "claim": items[i]["claim"], "source": items[i]["source"], "human": human[i],
          "judge": judged[i][0], "reason": judged[i][1]} for i in ids if i in judged], indent=1, ensure_ascii=False))
    print(json.dumps(summary, indent=1))
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["prepare", "check", "score"])
    ap.add_argument("--labeler", default="human", help="who labelled judge_labels.csv, recorded in the results")
    ap.add_argument("--budget", type=float, default=0.5)
    args = ap.parse_args()
    if args.step == "prepare":
        prepare()
    elif args.step == "check":
        check()
    else:
        score(budget=args.budget, labeler=args.labeler)
