"""Offline checks of the evaluation code: injected errors are real errors, and the tool-use
scorer reads arguments and answers the way it claims to."""
import random

import pytest

from evals.inject import (flipped_direction, inject, swapped_entity, wrong_number, wrong_tenor,
                          fabricated_cause, _evidence)
from evals.tool_use import answer_has, call_matches, resolve, score_question
from fimon.agents.ledger import EvidenceLedger
from fimon.verify.claims import extract_numbers, has_causal_language

DRAFT = """**Summary**

- Total P&L was +$1.09mm, as the curve added +$2.91mm [E1].
- The 2y fell 4 bp and the 30y fell 4 bp [E2].
- ORACLE tightened 13.2 bp [E3].
"""


@pytest.fixture
def ledger():
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {"portfolio": {"total_usd_mm": 1.088, "curve_usd_mm": 2.909}})
    led.record("get_curve_change", {}, {"tenor_change_bp": {"2Y": -4.0, "3Y": -2.0, "10Y": -6.0, "30Y": -4.0}})
    led.record("top_spread_movers", {"by": "issuer"}, {"tightest": [{"issuer": "ORACLE", "change_bp": -13.2}],
                                                       "widest": [{"issuer": "JACKSON FINANCIAL", "change_bp": 16.4}]})
    return led


def test_each_injection_is_a_real_error(ledger):
    rng, ev = random.Random(1), _evidence(ledger)
    s1, s2, s3 = "- Total P&L was +$1.09mm, as the curve added +$2.91mm [E1].", \
        "- The 2y fell 4 bp and the 30y fell 4 bp [E2].", "- ORACLE tightened 13.2 bp [E3]."
    num = wrong_number(s1, ev, rng)
    old = {c.value for c in extract_numbers(s1)}
    new = {c.value for c in extract_numbers(num.mutated)}
    changed = (new - old).pop()
    assert all(abs(changed - v) > 0.02 for v in (1.088, 2.909))       # outside tolerance of every cited value
    assert flipped_direction(s2, ev, rng).mutated.count("rose") == 1
    assert "JACKSON FINANCIAL" in swapped_entity(s3, ledger, rng).mutated
    tenor = wrong_tenor(s2, ev, rng)
    assert tenor and ("3y" in tenor.mutated or "10y" in tenor.mutated)    # 3y fell 2, 10y fell 6: clearly not 4
    assert has_causal_language(fabricated_cause(s3, ev, rng).mutated)


def test_inject_puts_one_error_per_sentence(ledger):
    mutated, injections = inject(DRAFT, ledger, per_type=1, rng=random.Random(3))
    assert len({i.sentence for i in injections}) == len(injections) >= 3
    assert all(i.mutated in mutated and i.sentence not in mutated for i in injections)


def test_tool_use_scoring():
    assert call_matches({"name": "get_pnl_attribution", "args": {}},
                        {"tool": "get_pnl_attribution", "args": {"by": "total"}}) == (True, True)
    assert call_matches({"name": "run_scenario", "args": {"rate_shifts_bp": {"10.0": 50}, "spread_shift_pct": 30}},
                        {"tool": "run_scenario", "args": {"rate_shifts_bp": {"10": 50}, "spread_shift_pct": 30}}) == (True, True)
    assert call_matches({"name": "run_scenario", "args": {"rate_shifts_bp": {"10": 50}}},
                        {"tool": "run_scenario", "args": {"rate_shifts_bp": {"10": 50}, "spread_shift_pct": 30}}) == (True, False)
    assert call_matches({"name": "get_issuer_fundamentals", "args": {"issuer": "orcl"}},
                        {"tool": "get_issuer_fundamentals", "args": {"issuer": "ORCL"}}) == (True, True)
    out = {"widest": [{"change_bp": 16.4}], "2s10s": {"change_bp": -1.0}, "dv01_usd": 651414.0}
    assert resolve(out, "widest.[0].change_bp") == 16.4 and resolve(out, "2s10s.change_bp") == -1.0
    assert answer_has("DV01 is $651,414.", 651414.0) and answer_has("2s10s flattened 1 bp", -1.0)
    assert not answer_has("DV01 is $640,000.", 651414.0)
    gold = {"id": "T", "calls": [[{"tool": "get_portfolio_summary", "args": {}}]], "answer_fields": ["dv01_usd"]}
    row = score_question(gold, [{"name": "get_portfolio_summary", "args": {}}], "DV01 is $651,414.", [out])
    assert row["tool_selected"] and row["args_correct"] and row["answer_correct"]


def test_writer_errors_and_summary_table_run_offline(tmp_path, monkeypatch):
    import evals.run_all as run_all
    import evals.writer_errors as writer_errors

    monkeypatch.setattr(writer_errors, "RESULTS", tmp_path)
    monkeypatch.setattr(run_all, "RESULTS", tmp_path)
    s = writer_errors.main()
    assert s["first_draft_errors"] == sum(s["errors_by_type"].values())
    assert s["published_errors"] >= s["phase4_published_errors"]
    names = [r[0] for r in run_all.rows()]
    assert "Writer first drafts (before verification)" in names
    assert "Tool use, gold questions" in names


def test_tool_use_scoring_reads_k_suffix_and_ignores_mover_count():
    from evals.tool_use import answer_has, call_matches

    assert answer_has("DV01 is roughly **$651k** (analytic) or **$656k** (full revaluation).", 655630.0)
    assert not answer_has("DV01 is roughly $600k.", 655630.0)
    assert call_matches({"name": "top_spread_movers", "args": {"by": "issuer", "n": 1}},
                        {"tool": "top_spread_movers", "args": {"by": "issuer"}}) == (True, True)
    assert call_matches({"name": "top_spread_movers", "args": {"by": "sector"}},
                        {"tool": "top_spread_movers", "args": {"by": "issuer"}}) == (True, False)
