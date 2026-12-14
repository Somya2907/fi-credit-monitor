"""The claim verifier uses deterministic measurements and scripted model responses."""
import json
from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage

from fimon.agents.ledger import CostCapExceeded, EvidenceLedger
from fimon.verify.claims import Claim, extract_numbers, sentences
from fimon.verify.verifier import _values, verify_claim, verify_draft


@pytest.fixture
def ledger():
    led = EvidenceLedger()
    led.record("top_spread_movers", {"by": "issuer"}, {
        "widest": [{"issuer": "ACME CORP", "ticker": "ACM", "change_bp": 4.48},
                   {"issuer": "BETA INC", "ticker": "BET", "change_bp": 7.0}],
        "tightest": [{"issuer": "OMEGA", "change_bp": -4.48}],
    })
    led.record("get_curve_change", {}, {"tenor_change_bp": {"10Y": -4.4, "30Y": 4.4},
                                        "level_day1_pct": {"10Y": 4.88}})
    led.record("get_portfolio_summary", {}, {"market_value_usd_mm": 1009.7, "mod_duration_y": 6.4512,
                                             "notes": "DV01 is USD per 1bp"})
    led.record("get_pnl_attribution", {}, {"portfolio": {"curve_usd_mm": 2.909, "total_usd_mm": 1.088},
                                            "definitions": {"curve": "CMT par curve contribution"}})
    led.record("top_spread_movers", {"by": "sector"}, {"widest": [{"sector": "Energy", "change_bp": 4.9}]})
    led.record("get_issuer_fundamentals", {"issuer": "ACM"}, {
        "issuer": "ACME CORP", "ticker": "ACM", "metrics": {"total_debt": {"value_usd_bn": 129.54}},
        "changes": {"total_debt_pct": 39.9}, "change_units": {"total_debt_pct": "%"},
    })
    led.record("run_scenario", {"rate_shifts_bp": {"10": -50}}, {
        "shock": {"rate_shifts_bp_by_tenor_y": {"10": -50}},
        "pnl_by_asset_type_usd_mm": {"treasury": 17.58, "corporate": -5.16},
    })
    return led


@pytest.fixture
def evidence(ledger):
    return {entry["id"]: _values(entry["output"]) for entry in ledger.entries}


def test_rule_extraction_preserves_units_signs_and_citations():
    text = ("Duration was 6.45y, exposure +$1,009.7mm, leverage 4.33x and change −4.5 bp [E1, E2]. "
            "On 2026-12-11 the 10y, 1.5y and 2s10s were reported alongside a 10-K dated 11 Dec 2026.")
    first, second = sentences(text)
    claims = extract_numbers(first)
    assert [(c.value, c.unit) for c in claims] == [(6.45, "y"), (1009.7, "usd_mm"), (4.33, "x"), (-4.5, "bp")]
    assert all(c.cited_evidence == ("E1", "E2") for c in claims)
    assert extract_numbers(second) == []
    assert extract_numbers("Acme Corp. reported 10-Ks for 10 issuers.")[0].value == 10
    assert len(sentences("Acme Corp. widened 4bp [E1]. The 10-year yield fell 4bp [E2].")) == 2
    assert [(c.value, c.unit) for c in extract_numbers("The 10-year yield fell 4–5bp.")] == [(4, "bp"), (5, "bp")]
    assert extract_numbers("Portfolio P&L was $-2.3mm.")[0].value == -2.3


@pytest.mark.parametrize("value,unit,entity,direction,field,eid,status,reason", [
    (4.0, "bp", "ACME", "up", "widest.change_bp", "E1", "verified", "supports"),
    (6.0, "bp", "ACME", "up", "widest.change_bp", "E1", "mismatch", "tolerance"),
    (4.48, "bp", "ACME", "down", "widest.change_bp", "E1", "mismatch", "direction"),
    (4.48, "pct", "ACME", None, "widest.change_bp", "E1", "mismatch", "field and unit"),
    (4.48, "bp", "Beta", "up", "widest.change_bp", "E1", "mismatch", "tolerance"),
    (4.48, "bp", "Nonexistent", "up", "widest.change_bp", "E1", "mismatch", "does not match"),
    (4.4, "bp", "30y", "down", "tenor_change_bp.10Y", "E2", "mismatch", "does not match"),
    (4.4, "bp", "10-year", "down", "tenor_change_bp.10Y", "E2", "verified", "supports"),
    (4.9, "bp", "Technology", "up", "widest.change_bp", "E5", "mismatch", "does not match"),
    (1000, "usd_mm", None, None, "market_value_usd_mm", "E3", "verified", "supports"),
    (990, "usd_mm", None, None, "market_value_usd_mm", "E3", "mismatch", "tolerance"),
    (6.46, "y", None, None, "mod_duration_y", "E3", "verified", "supports"),
    (6.49, "y", None, None, "mod_duration_y", "E3", "mismatch", "tolerance"),
    (1, "bp", None, None, "notes", "E3", "verified", "supports"),
    (129.54, "usd_bn", "ACM", None, "metrics.total_debt.value_usd_bn", "E6", "verified", "supports"),
    (39.9, "pct", "ACM", "up", "changes.total_debt_pct", "E6", "verified", "supports"),
    (-50, "bp", "10y", "down", "shock.rate_shifts_bp_by_tenor_y.10", "E7", "verified", "supports"),
    (-5.16, "usd_mm", "corporate", "down", "pnl_by_asset_type_usd_mm.corporate", "E7", "verified", "supports"),
    # tenor written with curve words ("10y CMT", "10-year Treasury yield"), as live briefs do
    (4.4, "bp", "10y CMT", "down", "tenor_change_bp.10Y", "E2", "verified", "supports"),
    (4.88, "pct", "the 10-year Treasury yield", None, "level_day1_pct.10Y", "E2", "verified", "supports"),
    (3.0, "bp", "10y CMT", "down", "tenor_change_bp.10Y", "E2", "mismatch", "tolerance"),
    (4.4, "bp", "30y CMT", "down", "tenor_change_bp.30Y", "E2", "mismatch", "direction"),
    # a field hint that names no field of the cited entry falls back to the entry's values
    (129.54, "usd_bn", "ACM", None, "watchlist.total_debt_usd_bn", "E6", "verified", "supports"),
    (120.0, "usd_bn", "ACM", None, "watchlist.total_debt_usd_bn", "E6", "mismatch", "tolerance"),
    (129.54, "usd_bn", "Beta", None, "watchlist.total_debt_usd_bn", "E6", "mismatch", "does not match"),
    (129.54, "usd_bn", "ACM", None, "metrics.total_debt.value_usd_bn", "E1", "mismatch", "field and unit"),
    (1, "bp", None, None, "", "E3", "verified", "supports"),
])
def test_claim_check(evidence, value, unit, entity, direction, field, eid, status, reason):
    claim = Claim("Claim text", value, unit, entity, direction, (eid,), field)
    finding = verify_claim(claim, evidence)
    assert finding.status == status and reason in finding.reason


def test_sign_rounding_and_citations(evidence):
    claim = Claim("Portfolio gained $1.09mm", 1.09, "usd_mm", cited_evidence=("E4",),
                  field="portfolio.total_usd_mm", number="$1.09mm")
    assert verify_claim(claim, evidence).status == "verified"
    assert verify_claim(replace(claim, value=-1.09, number="−$1.09mm"), evidence).status == "mismatch"
    assert verify_claim(replace(claim, cited_evidence=()), evidence).status == "unsupported"
    assert verify_claim(replace(claim, cited_evidence=("E4", "E99")), evidence).status == "unsupported"
    assert verify_claim(replace(claim, value=1.1, number="$1.1mm"), evidence).status == "verified"


def test_direction_of_yield_level_needs_a_change_field(evidence):
    claim = Claim("The 10y rose", entity="10y", direction="up", cited_evidence=("E2",),
                  field="level_day1_pct.10Y", kind="direction")
    assert verify_claim(claim, evidence).status == "mismatch"


def invoke_responses(*responses):
    remaining = iter(responses)
    seen = []

    def invoke(stage, messages):
        seen.append((stage, json.loads(messages[-1].content)))
        response = next(remaining)
        if isinstance(response, Exception):
            raise response
        return AIMessage(json.dumps(response))

    return invoke, seen


def test_causal_claims_use_only_their_cited_outputs(ledger):
    draft = ("Portfolio gained because of the Treasury curve move [E4]. "
             "Acme widened due to an earnings miss [E1]. "
             "The Treasury move was caused by the Fed.")
    invoke, seen = invoke_responses(
        {"numeric": [], "directional": [], "causal": [0, 1]},
        {"judgments": [{"id": 0, "supported": True, "reason": "Curve contribution was positive."},
                       {"id": 1, "supported": False, "reason": "No earnings information in the spread data."}]},
    )
    findings, stop = verify_draft(draft, ledger, invoke)
    assert stop is None
    assert {f.claim.text: f.status for f in findings} == {
        "Portfolio gained because of the Treasury curve move [E4].": "verified",
        "Acme widened due to an earnings miss [E1].": "unsupported",
        "The Treasury move was caused by the Fed.": "unsupported",
    }
    assert [stage for stage, _ in seen] == ["claim_extraction", "entailment"]
    assert [set(item["evidence"]) for item in seen[1][1]] == [{"E4"}, {"E1"}]


def test_missing_model_results_fail_closed(ledger):
    invoke, _ = invoke_responses({"numeric": [], "directional": [], "causal": []})
    findings, _ = verify_draft("Acme widened 4bp [E1].", ledger, invoke)
    assert findings[0].status == "unsupported"
    assert "incomplete" in findings[0].reason


def test_unparsed_quantity_and_direction_without_number(ledger):
    draft = "Two issuers widened [E1]. The 10y rose [E2]."
    invoke, _ = invoke_responses({
        "numeric": [],
        "directional": [{"sentence": 1, "field": "tenor_change_bp.10Y", "entity": "10y", "direction": "up"}],
        "causal": [],
        "unparsed": [0],
    })
    findings, _ = verify_draft(draft, ledger, invoke)
    assert [finding.status for finding in findings] == ["unsupported", "mismatch"]


def test_budget_stopping_judge_preserves_completed_numeric_checks(ledger):
    invoke, _ = invoke_responses(
        {"numeric": [{"anchor": 0, "field": "portfolio.total_usd_mm"}], "directional": [], "causal": []},
        CostCapExceeded("cost cap reached"),
    )
    findings, stop = verify_draft("P&L was $1.09mm due to the Treasury curve [E4].", ledger, invoke)
    assert stop == "cost cap reached"
    assert [finding.status for finding in findings] == ["verified", "unsupported"]
