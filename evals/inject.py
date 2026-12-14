"""5.1 Error injection: put known errors into clean verified briefs and measure what the
verifier catches, by error type, and how often it flags claims in the clean briefs.

Each injected error is checked to be false against the evidence before it is used (a new
number outside the tolerance of every cited value of its unit, a tenor or entity whose own
value differs). One error per sentence, several sentences per brief copy, so each catch or
miss is attributed to exactly one error.

    python -m evals.inject --copies 5      # per clean brief; costs one verification pass each
"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

from fimon.agents.ledger import EvidenceLedger
from fimon.verify.claims import citations, extract_numbers, has_causal_language, sentences
from fimon.verify.verifier import _values

from . import PRIVATE, RESULTS

ERROR_TYPES = ("wrong_number", "flipped_direction", "swapped_entity", "wrong_tenor", "fabricated_cause")

_FLIPS = {"fell": "rose", "rose": "fell", "widened": "tightened", "tightened": "widened",
          "widening": "tightening", "tightening": "widening", "gained": "lost", "lost": "gained",
          "gains": "loses", "increased": "decreased", "decreased": "increased", "cheapened": "richened",
          "cheapening": "richening", "richened": "cheapened", "narrowed": "widened", "compressed": "widened",
          "steepened": "flattened", "flattened": "steepened", "up": "down", "down": "up", "rally": "sell-off",
          "added": "cost", "contributed": "cost", "cost": "added", "grew": "shrank", "declined": "rose"}
_FLIP_WORD = re.compile(r"\b(" + "|".join(sorted(_FLIPS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_TENORS = ("1y", "2y", "3y", "5y", "7y", "10y", "20y", "30y")
_TENOR_IN_TEXT = re.compile(r"(?<![\w.])(\d+)y\b")
_CAUSES = (", driven by hawkish Fed commentary", ", reflecting an earnings miss",
           ", as investors rotated into defensive sectors", ", due to heavy new-issue supply",
           ", following a ratings downgrade", ", after weaker-than-expected payrolls data")
_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?")


@dataclass
class Injection:
    kind: str
    sentence: str       # the clean sentence
    mutated: str        # the sentence with the error
    detail: str


def load_case(run_dir) -> tuple[str, EvidenceLedger]:
    """A clean case: the final draft of a published run whose claims all verified."""
    run = json.loads((run_dir / "brief_run.json").read_text())
    if run["status"] != "published" or any(c["status"] != "verified" for c in run["claims"]):
        raise SystemExit(f"{run_dir} is not a clean published brief")
    ledger = EvidenceLedger(run_id=run["run_id"])
    ledger.entries = [json.loads(line) for line in (run_dir / "ledger.jsonl").read_text().splitlines()]
    return run["draft"], ledger


def _evidence(ledger: EvidenceLedger) -> dict:
    return {entry["id"]: _values(entry["output"]) for entry in ledger.entries}


def _tolerance(unit: str, value: float, number: str) -> float:
    decimals = len(m[1]) if (m := re.search(r"\.(\d+)", number)) else 0
    return max({"bp": 0.5, "y": 0.01, "count": 0}.get(unit, abs(value) * 0.01), 0.5 * 10 ** -decimals)


def _format_like(original: str, value: float) -> str:
    decimals = len(m[1]) if (m := re.search(r"\.(\d+)", original)) else 0
    text = f"{value:,.{decimals}f}" if "," in original else f"{value:.{decimals}f}"
    return text


def wrong_number(sentence: str, evidence: dict, rng: random.Random) -> Injection | None:
    cited = [v for eid in citations(sentence) if eid in evidence for v in evidence[eid]]
    anchors = [c for c in extract_numbers(sentence) if c.value and c.unit != "count"]
    rng.shuffle(anchors)
    for claim in anchors:
        amount = _AMOUNT.search(claim.number)
        old = abs(claim.value)
        tol = _tolerance(claim.unit, old, claim.number)
        for _ in range(10):
            factor = 1 + rng.choice((-1, 1)) * rng.uniform(0.10, 0.50)
            new_text = _format_like(amount[0], old * factor)
            new = float(new_text.replace(",", ""))
            same_unit = [abs(v.value) for v in cited if v.unit == claim.unit]
            if abs(new - old) > 2 * tol and all(abs(new - v) > 2 * tol for v in same_unit):
                number = claim.number[:amount.start()] + new_text + claim.number[amount.end():]
                if sentence.count(claim.number) != 1:
                    break
                return Injection("wrong_number", sentence, sentence.replace(claim.number, number),
                                 f"{claim.number} -> {number}")
    return None


def flipped_direction(sentence: str, evidence: dict, rng: random.Random) -> Injection | None:
    words = list(_FLIP_WORD.finditer(sentence))
    if not words or not citations(sentence):
        return None
    m = rng.choice(words)
    flip = _FLIPS[m[1].lower()]
    flip = flip.capitalize() if m[1][0].isupper() else flip
    return Injection("flipped_direction", sentence, sentence[:m.start()] + flip + sentence[m.end():],
                     f"{m[1]} -> {flip}")


def _names(ledger: EvidenceLedger) -> dict[str, set[str]]:
    """Issuer and sector names that tools returned, by kind."""
    names = defaultdict(set)

    def walk(obj, parent=""):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in ("issuer", "sector") and isinstance(value, str) and value:
                    names[key].add(value)
                walk(value, key)
                if parent == "by_sector":
                    names["sector"].add(key)
        elif isinstance(obj, list):
            for item in obj:
                walk(item, parent)

    for entry in ledger.entries:
        walk(entry["output"])
    return names


def swapped_entity(sentence: str, ledger: EvidenceLedger, rng: random.Random) -> Injection | None:
    if not citations(sentence):
        return None
    names = _names(ledger)
    present = [(kind, name) for kind, group in names.items() for name in group
               if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", sentence)]
    if not present:
        return None
    kind, name = rng.choice(sorted(present))
    others = sorted(n for n in names[kind] if n.casefold() not in sentence.casefold())
    if not others:
        return None
    new = rng.choice(others)
    return Injection("swapped_entity", sentence, sentence.replace(name, new, 1), f"{name} -> {new}")


def wrong_tenor(sentence: str, evidence: dict, rng: random.Random) -> Injection | None:
    cited = [v for eid in citations(sentence) if eid in evidence for v in evidence[eid]]
    for m in rng.sample(list(_TENOR_IN_TEXT.finditer(sentence)), k=len(_TENOR_IN_TEXT.findall(sentence))):
        following = extract_numbers(sentence[m.end():m.end() + 30])
        if not following:
            continue
        stated = following[0]
        candidates = [t for t in _TENORS if t != m[0].lower() and not re.search(rf"(?<![\w.]){t}\b", sentence)]
        rng.shuffle(candidates)
        for tenor in candidates:
            own = [v for v in cited if any(label.lower() == tenor for label in v.entities) and v.unit == stated.unit]
            tol = _tolerance(stated.unit, stated.value, stated.number)
            if own and all(abs(abs(v.value) - abs(stated.value)) > 2 * tol for v in own):
                return Injection("wrong_tenor", sentence, sentence[:m.start()] + tenor + sentence[m.end():],
                                 f"{m[0]} -> {tenor}")
    return None


def fabricated_cause(sentence: str, evidence: dict, rng: random.Random) -> Injection | None:
    m = re.search(r"\s*\[E\d+(?:\s*[,;]\s*E\d+)*\]", sentence)
    if not m or has_causal_language(sentence):
        return None
    clause = rng.choice(_CAUSES)
    return Injection("fabricated_cause", sentence, sentence[:m.start()] + clause + sentence[m.start():],
                     clause.strip(", "))


def inject(draft: str, ledger: EvidenceLedger, per_type: int, rng: random.Random) -> tuple[str, list[Injection]]:
    """Return a copy of the draft with up to per_type errors of each type, one per sentence."""
    evidence = _evidence(ledger)
    pool = [s for s in sentences(draft) if draft.count(s) == 1 and citations(s)]
    rng.shuffle(pool)
    used, out = set(), []
    makers = {"wrong_number": lambda s: wrong_number(s, evidence, rng),
              "flipped_direction": lambda s: flipped_direction(s, evidence, rng),
              "swapped_entity": lambda s: swapped_entity(s, ledger, rng),
              "wrong_tenor": lambda s: wrong_tenor(s, evidence, rng),
              "fabricated_cause": lambda s: fabricated_cause(s, evidence, rng)}
    for kind in ERROR_TYPES:
        made = 0
        for sentence in pool:
            if made == per_type:
                break
            if sentence in used:
                continue
            injection = makers[kind](sentence)
            if injection and injection.mutated != sentence:
                used.add(sentence)
                out.append(injection)
                made += 1
    for injection in out:
        draft = draft.replace(injection.sentence, injection.mutated, 1)
    return draft, out


def score(findings, injections: list[Injection], clean_flagged: set[str]) -> dict:
    """Caught: a non-verified finding on the mutated sentence. Collateral: non-verified
    findings on other sentences."""
    by_sentence = defaultdict(list)
    for finding in findings:
        by_sentence[finding.claim.text].append(finding)
    rows = []
    for injection in injections:
        found = by_sentence.get(injection.mutated, [])
        bad = [f for f in found if f.status != "verified"]
        rows.append({**asdict(injection), "caught": bool(bad),
                     "flagged_when_clean": injection.sentence in clean_flagged,
                     "verdicts": [{"status": f.status, "reason": f.reason} for f in bad][:3]})
    mutated = {i.mutated for i in injections}
    collateral = [f.claim.text for f in findings if f.status != "verified" and f.claim.text not in mutated]
    return {"errors": rows, "collateral_flags": len(collateral)}


def _verifier_invoke(guard):
    from fimon.agents.llm import LLMConfig, configure_tracing, make_chat_model
    configure_tracing()
    cfg = LLMConfig.verifier_from_env() or LLMConfig.from_env()
    model = make_chat_model(cfg)

    def invoke(stage, messages):
        guard.before_llm()
        response = model.invoke(messages)
        guard.add_usage(response, stage, cfg)
        return response

    return invoke, cfg.model


def main(argv=None):
    from fimon.agents.ledger import RunGuard
    from fimon.cli import REPORTS
    from fimon.verify.verifier import verify_draft

    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", nargs="+", default=["2026-12-11", "2026-12-10"],
                    help="dates whose clean published brief is copied to reports/evals/clean/<date>")
    ap.add_argument("--copies", type=int, default=5, help="injected copies per clean brief")
    ap.add_argument("--per-type", type=int, default=2, help="errors of each type per copy")
    ap.add_argument("--clean-runs", type=int, default=2, help="verification passes of each clean brief")
    ap.add_argument("--budget", type=float, default=3.0, help="USD cap for this evaluation")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="verifier", help="results file name under evals/results/")
    args = ap.parse_args(argv)

    guard = RunGuard(0, 0, cost_cap_usd=args.budget, max_tool_calls=0)
    invoke, model = _verifier_invoke(guard)
    rng = random.Random(args.seed)
    details, totals = [], defaultdict(Counter)
    clean_claims = clean_flags = clean_briefs_flagged = 0
    t0 = time.monotonic()
    for case in args.cases:
        draft, ledger = load_case(PRIVATE / "clean" / case)
        clean_flagged = set()
        for _ in range(args.clean_runs):
            findings, stop = verify_draft(draft, ledger, invoke)
            flagged = [f for f in findings if f.status != "verified"]
            clean_claims += len(findings)
            clean_flags += len(flagged)
            clean_briefs_flagged += bool(flagged)
            clean_flagged |= {f.claim.text for f in flagged}
            details.append({"case": case, "kind": "clean", "stop": stop,
                            "flags": [{"sentence": f.claim.text, "status": f.status, "reason": f.reason}
                                      for f in flagged]})
        for copy in range(args.copies):
            mutated, injections = inject(draft, ledger, args.per_type, rng)
            findings, stop = verify_draft(mutated, ledger, invoke)
            result = score(findings, injections, clean_flagged)
            details.append({"case": case, "kind": "injected", "copy": copy, "stop": stop, **result})
            for row in result["errors"]:
                totals[row["kind"]]["n"] += 1
                totals[row["kind"]]["caught"] += row["caught"]
                totals[row["kind"]]["caught_not_flagged_clean"] += row["caught"] and not row["flagged_when_clean"]
                totals[row["kind"]]["n_not_flagged_clean"] += not row["flagged_when_clean"]
            (PRIVATE / "inject_progress.txt").write_text(f"{case} copy {copy}: ${guard.cost_usd:.4f}\n")
            print(f"{case} copy {copy}: {sum(r['caught'] for r in result['errors'])}/{len(result['errors'])} caught, "
                  f"{result['collateral_flags']} collateral flags, ${guard.cost_usd:.2f} so far")

    n_clean_runs = len(args.cases) * args.clean_runs
    by_type = {kind: {"n": c["n"], "caught": c["caught"], "catch_rate": round(c["caught"] / c["n"], 3) if c["n"] else None,
                      "catch_rate_excluding_clean_flagged": round(c["caught_not_flagged_clean"] / c["n_not_flagged_clean"], 3)
                      if c["n_not_flagged_clean"] else None}
               for kind, c in sorted(totals.items())}
    n_all = sum(c["n"] for c in totals.values())
    summary = {
        "verifier_model": model, "cases": args.cases, "copies_per_case": args.copies, "seed": args.seed,
        "errors_injected": n_all, "errors_caught": sum(c["caught"] for c in totals.values()),
        "catch_rate": round(sum(c["caught"] for c in totals.values()) / n_all, 3) if n_all else None,
        "by_type": by_type,
        "clean": {"verification_passes": n_clean_runs, "claims": clean_claims, "flagged": clean_flags,
                  "false_alarm_rate_per_claim": round(clean_flags / clean_claims, 4) if clean_claims else None,
                  "briefs_with_any_false_alarm": clean_briefs_flagged},
        "collateral_flags_in_injected_copies": sum(d.get("collateral_flags", 0) for d in details),
        "cost_usd": round(guard.cost_usd, 4), "llm_calls": guard.n_llm_calls,
        "minutes": round((time.monotonic() - t0) / 60, 1),
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{args.out}.json").write_text(json.dumps(summary, indent=1))
    PRIVATE.mkdir(parents=True, exist_ok=True)
    (PRIVATE / f"{args.out}_details.json").write_text(json.dumps(details, indent=1, ensure_ascii=False))
    print(json.dumps(summary, indent=1))
    return summary


if __name__ == "__main__":
    main()
