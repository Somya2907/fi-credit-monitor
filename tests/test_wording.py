"""Deterministic wording checks: each case is an injected error the verifier missed (5.1),
paired with the correct sentence, which must still verify."""
import json

import pytest
from langchain_core.messages import AIMessage

from fimon.agents.ledger import EvidenceLedger
from fimon.verify import wording
from fimon.verify.claims import extract_numbers
from fimon.verify.verifier import verify_draft


def test_tenor_binding():
    assert wording.bound_tenor("3M and 6M rose 1 bp, and 3y fell ", " [E3].") == "3y"
    assert wording.bound_tenor("bucket hedge: $", " 2y, $32") == "2y"
    assert wording.bound_tenor("from 2y outward, 2y −4 bp, ", "") is None      # a number in between
    # approximate bucket tenors bind to the number before them, marked approximate
    assert wording.bound_tenor("ranging from 1.4 bp (~1y) to ", " (~15y)") == "≈15y"
    assert wording.bound_tenor("ranging from ", " (≈1y) t") == "≈1y"


@pytest.mark.parametrize("clause, span", [
    ("CMT par yields fell 4–5 bp from 2y through 30y", (2.0, 30.0)),
    ("2y–30y yields fell 4–5 bp", (2.0, 30.0)),
    ("yields fell 3–5 bp from 1y outward", (1.0, float("inf"))),
    ("front end 1M through 6M was unchanged", (1 / 12, 0.5)),
    ("basis widened 1.4–3.0 bp across maturities", None),
])
def test_tenor_span(clause, span):
    assert wording.tenor_span(clause) == span


@pytest.mark.parametrize("sentence, far", [
    ("CMT par yields were unchanged to +1 bp at the front end (1M–6M) [E3].", 1.0),
    ("front end flat to up 1 bp [E3].", 1.0),
    ("front end flat to down 2 bp [E3].", -2.0),
    ("front end was unchanged [E3].", None),
])
def test_flat_to(sentence, far):
    assert wording.flat_to(sentence) == far


@pytest.mark.parametrize("before,unit,expected", [
    ("Curve cost ", "usd_mm", ("cost", "down")),
    ("BROADCOM also widened ", "bp", ("widened", "up")),
    ("yields rose ", "bp", ("rose", "up")),
    ("Treasury basis cheapening (", "usd_mm", None),     # a move verb does not sign a P&L amount
    ("Total debt rose to ", "usd_bn", None),             # "rose to" introduces a level
    ("4.33x, up from ", "x", None),
])
def test_verb_direction(before, unit, expected):
    assert wording.verb_direction(before, unit) == expected


def test_sign_conflict_and_level_comparisons():
    assert wording.sign_conflict("+$2.91mm", "down") and wording.sign_conflict("−1.5 bp", "up")
    assert not wording.sign_conflict("−$1.56mm", "down") and not wording.sign_conflict("1.5 bp", "up")
    assert wording.level_conflicts("Total debt fell to $129.54bn from $92.57bn [E7].")
    assert not wording.level_conflicts("Total debt rose to $129.54bn from $92.57bn [E7].")
    assert not wording.level_conflicts("Debt/EBITDA of 4.33x, up from 3.88x [E7].")
    assert wording.level_conflicts("Debt/EBITDA of 4.33x, down from 3.88x [E7].")


def test_move_phrases():
    assert wording.move_phrases("offset by Treasury basis cheapening (−$1.56mm) and spread tightening") == [
        ("Treasury basis cheapening", "basis", "up"), ("spread tightening", "spread", "down")]
    assert wording.move_phrases("Treasury cash prices richened versus CMT") == [
        ("Treasury cash prices richened", "basis", "down")]
    assert wording.move_phrases("Energy spreads widened 4.9 bp") == []


@pytest.fixture
def ledger():
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {
        "portfolio": {"curve_usd_mm": 2.909, "spread_usd_mm": -0.706, "basis_usd_mm": -1.558},
        "corp_spread_change_bp": {"net_of_treasury_basis": 2.3, "vs_cmt": 4.5},
        "treasury_basis_bp_by_maturity_y": {"0.949": 1.4, "15.303": 3.0}})
    led.record("get_curve_change", {}, {"tenor_change_bp": {"1Y": -1.0, "2Y": -4.0, "3Y": -3.0, "5Y": -5.0}})
    led.record("get_issuer_fundamentals", {}, {"issuer": "ORACLE", "metrics": {"total_debt": {"value_usd_bn": 129.54}},
                                               "prior_metrics": {"total_debt": {"value_usd_bn": 92.57}}})
    return led


def run(ledger, sentence, numeric):
    """The extractor is scripted to read every number the 'wrong' way (field only, no entity,
    no direction), so the result shows what the wording rules alone decide."""
    def invoke(stage, messages):
        if stage == "claim_extraction":
            return AIMessage(json.dumps({"numeric": numeric, "directional": [], "causal": []}))
        return AIMessage(json.dumps({"judgments": []}))
    findings, _ = verify_draft(sentence, ledger, invoke)
    return {f.status for f in findings}


@pytest.mark.parametrize("sentence,field,status", [
    ("Curve cost +$2.91mm [E1].", "portfolio.curve_usd_mm", "mismatch"),
    ("Curve added +$2.91mm [E1].", "portfolio.curve_usd_mm", "verified"),
    ("The 3y fell 1 bp [E2].", "tenor_change_bp.1Y", "mismatch"),       # extractor bound it to 1y
    ("The 1y fell 1 bp [E2].", "tenor_change_bp.1Y", "verified"),
    ("The 2y rose 4 bp [E2].", "tenor_change_bp.2Y", "mismatch"),
    ("Spread tightening cost −$0.71mm [E1].", "portfolio.spread_usd_mm", "mismatch"),
    ("Spread widening cost −$0.71mm [E1].", "portfolio.spread_usd_mm", "verified"),
    ("Total debt fell to $129.54bn from $92.57bn [E3].", "metrics.total_debt.value_usd_bn", "mismatch"),
    ("Total debt rose to $129.54bn from $92.57bn [E3].", "metrics.total_debt.value_usd_bn", "verified"),
])
def test_wording_rules_decide_over_the_extractor(ledger, sentence, field, status):
    numeric = [{"anchor": i, "field": field if i == 0 else "prior_metrics.total_debt.value_usd_bn"}
               for i in range(len(extract_numbers(sentence)))]
    assert status in run(ledger, sentence, numeric)
    if status == "verified":
        assert run(ledger, sentence, numeric) == {"verified"}


def test_verb_sets_the_direction_of_an_unsigned_range(ledger):
    sentence = "Yields rose 3–5 bp from 2y through 5y [E2]."
    scope = ["tenor_change_bp.2Y", "tenor_change_bp.3Y", "tenor_change_bp.5Y"]
    numeric = [{"anchor": 0, "field": "", "direction": "down", "scope": scope},
               {"anchor": 1, "field": "", "direction": "down", "scope": scope}]
    assert run(ledger, sentence, numeric) == {"mismatch"}
    assert run(ledger, sentence.replace("rose", "fell"), numeric) == {"verified"}


def test_directional_basis_claim_with_move_word_does_not_crash_and_reads_the_word(ledger):
    """Live crash (set of lists), and 'cash prices richened' read as prices up."""
    def invoke(stage, messages):
        if stage == "claim_extraction":
            return AIMessage(json.dumps({"numeric": [], "causal": [], "directional": [
                {"sentence": 0, "field": "treasury_basis_bp_by_maturity_y.0.949", "entity": "Treasury cash prices",
                 "direction": "up"}]}))
        return AIMessage(json.dumps({"judgments": []}))
    findings, _ = verify_draft("Treasury cash prices cheapened versus CMT [E1].", ledger, invoke)
    assert {f.status for f in findings} == {"verified"}
    findings, _ = verify_draft("Treasury cash prices richened versus CMT [E1].", ledger, invoke)
    assert {f.status for f in findings} == {"mismatch"}


def test_basis_phrase_ignores_the_net_of_basis_spread_field(ledger):
    """Clean false alarm: 'basis richening' was checked against corp_spread_change_bp.net_of_treasury_basis."""
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {"corp_spread_change_bp": {"net_of_treasury_basis": 2.1},
                                           "treasury_basis_bp_by_maturity_y": {"0.9": -1.5, "8.7": -4.6}})
    def invoke(stage, messages):
        return AIMessage(json.dumps({"numeric": [], "directional": [], "causal": []}))
    findings, _ = verify_draft("Treasury basis richened across the curve [E1].", led, invoke)
    assert {f.status for f in findings} == {"verified"}


def test_change_to_level_parses_change_and_levels():
    from fimon.verify.wording import change_to_level

    [c] = change_to_level("ORACLE tightened 13.2 bp to 372.9 bp, generating +$0.093mm [E4].")
    assert c["change"] == -13.2 and c["end"] == 372.9 and c["start"] is None and c["change_dp"] == 1
    [c] = change_to_level("Spreads widened 4 bp from 100 bp to 104 bp [E1].")
    assert c["change"] == 4 and c["start"] == 100 and c["end"] == 104
    assert change_to_level("ORACLE tightened 13.2 bp; its z-spread is 372.9 bp [E4].") == []
