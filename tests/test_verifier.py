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
    assert extract_numbers("Positions are fixed at day-0 face and priced on day 1 [E1].") == []
    assert [(c.value, c.unit) for c in extract_numbers("INTEL coverage is –2.03× and leverage 4.91×.")] == [
        (-2.03, "x"), (4.91, "x")]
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
    # a descriptive subject of an aggregate field (seen live: "Total portfolio", "Treasury basis")
    (1.088, "usd_mm", "Total portfolio", None, "portfolio.total_usd_mm", "E4", "verified", "supports"),
    (1.5, "usd_mm", "Total portfolio", None, "portfolio.total_usd_mm", "E4", "mismatch", "tolerance"),
    # asset types in plural or with descriptive words; a named record must match its own value
    (17.58, "usd_mm", "Treasuries", None, "", "E7", "verified", "supports"),
    (17.58, "usd_mm", "corporates", None, "", "E7", "mismatch", "tolerance"),
    (-5.16, "usd_mm", "corporate bonds", "down", "", "E7", "verified", "supports"),
    # an issuer the hint put in the wrong list is found in its own list
    (4.48, "bp", "OMEGA", "down", "widest.change_bp", "E1", "verified", "supports"),
    (4.48, "bp", "OMEGA", "up", "widest.change_bp", "E1", "mismatch", "does not match"),
    # a direction attached to a level is not checked on the level; the level value still is
    (129.54, "usd_bn", "ACM", "up", "metrics.total_debt.value_usd_bn", "E6", "verified", "supports"),
    (100.0, "usd_bn", "ACM", "up", "metrics.total_debt.value_usd_bn", "E6", "mismatch", "tolerance"),
    (4.4, "bp", "10y bucket", "down", "tenor_change_bp.10Y", "E2", "verified", "supports"),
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
    assert "no interpretation" in findings[0].reason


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


def test_named_record_cannot_borrow_an_aggregate_value():
    led = EvidenceLedger()
    led.record("top_spread_movers", {}, {"median_change_bp": 1.0,
                                         "widest": [{"issuer": "ACME CORP", "change_bp": 4.0}]})
    evidence = {e["id"]: _values(e["output"]) for e in led.entries}
    acme = Claim("ACME widened 1bp", 1.0, "bp", "ACME", "up", ("E1",), "")
    assert verify_claim(acme, evidence).reason.startswith("The claimed value is outside")
    market = Claim("Spreads widened 1bp", 1.0, "bp", "the median issuer", "up", ("E1",), "")
    assert verify_claim(market, evidence).status == "verified"


@pytest.fixture
def curve_ledger():
    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": {
        "2Y": -4.0, "3Y": -3.0, "5Y": -5.0, "10Y": -5.0, "20Y": -5.0, "30Y": -4.0}})
    return led


ALL_TENORS = [f"tenor_change_bp.{t}" for t in ("2Y", "3Y", "5Y", "10Y", "20Y", "30Y")]
LONG_END = [f"tenor_change_bp.{t}" for t in ("5Y", "10Y", "20Y", "30Y")]


@pytest.mark.parametrize("sentence,scope,status,reason", [
    # live Opus error: the 3y fell 3 bp, so "4–5 bp from 2y through 30y" is false
    ("Yields fell 4–5 bp from 2y through 30y [E1].", ALL_TENORS, "mismatch", "tenor_change_bp.3Y = -3.0"),
    ("Yields fell 4–5 bp across the belly and long end [E1].", LONG_END, "verified", "All 4 values"),
    ("Yields fell 3–5 bp across the curve [E1].", ALL_TENORS, "verified", "All 6 values"),
    ("Yields fell 2–5 bp across the curve [E1].", ALL_TENORS, "mismatch", "smallest and largest"),
    ("Yields rose 4–5 bp across the belly and long end [E1].", LONG_END, "mismatch", "outside"),
])
def test_range_claims_cover_their_whole_scope(curve_ledger, sentence, scope, status, reason):
    numeric = [{"anchor": 0, "field": "tenor_change_bp.2Y", "direction": "down", "scope": scope},
               {"anchor": 1, "field": "tenor_change_bp.10Y", "direction": "down", "scope": scope}]
    if "rose" in sentence:
        numeric = [{**item, "direction": "up"} for item in numeric]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": [], "causal": []})
    findings, _ = verify_draft(sentence, curve_ledger, invoke)
    assert [f.status for f in findings] == [status, status]
    assert reason in findings[0].reason


def test_range_without_scope_falls_back_to_endpoint_checks(curve_ledger):
    numeric = [{"anchor": 0, "field": "tenor_change_bp.30Y", "direction": "down"},
               {"anchor": 1, "field": "tenor_change_bp.30Y", "direction": "down"}]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": [], "causal": []})
    findings, _ = verify_draft("The 30y fell 4–5 bp [E1].", curve_ledger, invoke)
    assert [f.status for f in findings] == ["verified", "mismatch"]


@pytest.mark.parametrize("quantity,flagged", [
    ("5 bp", False),               # anchored: the extractor over-reported
    ("2s10s", False),              # a slope label, not a quantity
    ("two issuers", True),         # a count in words is not anchored
    ("3 bp", False),               # digits not in the brief: an extractor error (digits are anchored by code)
    ("two desks", True),           # misquoted, but its number word is in the sentence: stays flagged
    ("DV01", False),               # a metric name, not a quantity
    ("slope held", False),         # words without a number: nothing to anchor
])
def test_unparsed_reports_are_checked_against_the_anchors(curve_ledger, quantity, flagged):
    sentence = "The 2s10s slope held while two issuers and the 5y fell 5 bp, moving DV01 [E1]."
    numeric = [{"anchor": 0, "field": "tenor_change_bp.5Y", "entity": "5y", "direction": "down"}]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": [], "causal": [],
                                  "unparsed": [{"sentence": 0, "quantity": quantity}]})
    findings, _ = verify_draft(sentence, curve_ledger, invoke)
    assert findings[0].status == "verified"
    assert any(f.reason.startswith("The sentence asserts") for f in findings) == flagged


def test_judgment_wrapped_in_prose_is_read(ledger):
    draft = "Portfolio gained because of the Treasury curve move [E4]."
    judged = {"judgments": [{"id": 0, "supported": True, "reason": "Curve contribution was positive."}]}
    responses = iter([json.dumps({"numeric": [], "directional": [], "causal": [0]}),
                      "Here is the assessment:\n" + json.dumps(judged) + "\nDone."])
    findings, _ = verify_draft(draft, ledger, lambda stage, msgs: AIMessage(next(responses)))
    assert [f.status for f in findings] == ["verified"]


@pytest.mark.parametrize("wrap", [lambda j: j, lambda j: "```json\n" + j + "\n```"])
def test_bare_judgment_list_is_read(ledger, wrap):
    """Live run 2026-12-15: Sonnet returned [{...}, {...}] without the "judgments" key, and
    every causal claim failed as invalid JSON."""
    draft = "Portfolio gained because of the curve move [E4]. The total rose because of the curve [E4]."
    items = [{"id": i, "reason": "Curve contribution was positive.", "supported": True} for i in (0, 1)]
    responses = iter([json.dumps({"numeric": [], "directional": [], "causal": [0, 1]}),
                      wrap(json.dumps(items, indent=2))])
    findings, _ = verify_draft(draft, ledger, lambda stage, msgs: AIMessage(next(responses)))
    assert [f.status for f in findings] == ["verified", "verified"]


@pytest.mark.parametrize("draft,quantity,flagged", [
    ("Curve summary. The 5y fell 5 bp [E1].", "5 bp", False),        # anchored where it occurs
    ("Curve summary. The 5y fell 5 bp [E1].", "four buckets", False),  # not in the brief at all
    ("Curve summary for two desks. The 5y fell 5 bp [E1].", "two curves", True),   # "two" is there
])
def test_misplaced_unparsed_quote(curve_ledger, draft, quantity, flagged):
    invoke, _ = invoke_responses({"numeric": [{"anchor": i, "field": "tenor_change_bp.5Y"} for i in
                                              range(len(extract_numbers(sentences(draft)[1])))],
                                  "directional": [], "causal": [],
                                  "unparsed": [{"sentence": 0, "quantity": quantity}]})
    findings, _ = verify_draft(draft, curve_ledger, invoke)
    assert any(f.reason.startswith("The sentence asserts") for f in findings) == flagged


@pytest.mark.parametrize("text,direction,status", [
    ("Spreads widened, costing money [E1].", "up", "verified"),
    ("Spreads tightened [E1].", "down", "mismatch"),
    ("Treasury basis cheapened [E1].", "up", "verified"),
    ("Treasury basis cheapened (a loss) [E1].", "down", "verified"),     # "down" read as the P&L
    ("Treasury basis richened (a loss) [E1].", "down", "mismatch"),      # the word is checked
    ("Spreads tightened, a loss [E1].", "down", "mismatch"),
])
def test_spread_direction_paired_with_pnl_uses_the_bp_change(text, direction, status):
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {"portfolio": {"spread_usd_mm": -0.706, "basis_usd_mm": -1.558},
                                           "corp_spread_change_bp": {"net_of_treasury_basis": 2.3},
                                           "treasury_basis_bp_by_maturity_y": {"1.6": 2.6, "8.7": 1.8}})
    evidence = {e["id"]: _values(e["output"]) for e in led.entries}
    field = "portfolio.basis_usd_mm" if "basis" in text else "portfolio.spread_usd_mm"
    entity = "Treasury basis" if "basis" in text else "Spreads"
    claim = Claim(text, entity=entity, direction=direction, cited_evidence=("E1",), field=field,
                  kind="direction")
    assert verify_claim(claim, evidence).status == status


def test_spread_rule_uses_the_entity_not_the_sentence():
    led = EvidenceLedger()
    led.record("run_scenario", {}, {"shock": {"spread_shift_bp": 0.0},
                                    "pnl_by_asset_type_usd_mm": {"treasury": 17.58}})
    evidence = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim("Under 60% spread widening, Treasuries gain $17.58mm [E1].", entity="Treasuries",
                  direction="up", cited_evidence=("E1",), field="pnl_by_asset_type_usd_mm.treasury",
                  kind="direction")
    assert verify_claim(claim, evidence).status == "verified"


def test_extraction_ignores_stray_keys(ledger):
    invoke, _ = invoke_responses({"numeric": [{"anchor": 0, "field": "portfolio.total_usd_mm", "unit": "usd_mm"}],
                                  "directional": [], "causal": [], "notes": "x"})
    findings, _ = verify_draft("Portfolio gained $1.09mm [E4].", ledger, invoke)
    assert [f.status for f in findings] == ["verified"]


def test_skipped_anchor_fails_alone_and_wrong_citation_is_named(ledger):
    invoke, _ = invoke_responses({"numeric": [{"anchor": 0, "field": "portfolio.total_usd_mm"},
                                              {"anchor": 2, "field": "tenor_change_bp.10Y", "entity": "10y",
                                               "direction": "down"}],
                                  "directional": [], "causal": []})
    draft = "Portfolio gained $1.09mm and curve $2.91mm [E4]. The 10y fell 4.4 bp [E4]."
    findings, _ = verify_draft(draft, ledger, invoke)
    assert [f.status for f in findings] == ["verified", "unsupported", "mismatch"]
    assert "no interpretation" in findings[1].reason
    assert "the cited entries (E4) have no field tenor_change_bp.10Y" in findings[2].reason


@pytest.mark.parametrize("sentence,direction,scope,status", [
    # live false negative: published as verified, but 3M and 6M rose 1 bp and 1y fell 1 bp
    ("Front-end rates were unchanged [E1].", "flat", ["tenor_change_bp.1M", "tenor_change_bp.3M",
                                                      "tenor_change_bp.1Y"], "mismatch"),
    ("The long end fell [E1].", "down", ["tenor_change_bp.10Y", "tenor_change_bp.20Y",
                                         "tenor_change_bp.30Y"], "verified"),
    ("The 30y fell [E1].", "down", [], "verified"),       # no group: the field alone
])
def test_group_direction_holds_for_every_member(sentence, direction, scope, status):
    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": {
        "1M": 0.0, "3M": 1.0, "1Y": -1.0, "10Y": -5.0, "20Y": -5.0, "30Y": -4.0}})
    invoke, _ = invoke_responses({"numeric": [], "causal": [], "directional": [
        {"sentence": 0, "field": "tenor_change_bp.1M" if "Front" in sentence else "tenor_change_bp.30Y",
         "direction": direction, "scope": scope}]})
    findings, _ = verify_draft(sentence, led, invoke)
    assert [f.status for f in findings] == [status]


def test_worded_ranges_and_bounds_are_parsed():
    parts = lambda t: [(c.value, c.unit, c.range_part) for c in extract_numbers(t)]
    assert parts("Yields moved 0 to 1 bp [E1].") == [(0, "bp", "low"), (1, "bp", "high")]
    assert parts("Yields moved between 0 bp and 1 bp [E1].") == [(0, "bp", "low"), (1, "bp", "high")]
    assert parts("2s10s narrowed 1 bp to 14 bp [E1].") == [(1, "bp", None), (14, "bp", None)]
    assert parts("Moves of ≤1 bp at every tenor [E1].") == [(1, "bp", "max")]
    assert parts("Yields moved no more than 1 bp [E1].") == [(1, "bp", "max")]


FLAT_CURVE = {"tenor_change_bp": {"6M": 0.0, "1Y": 0.0, "3Y": 1.0, "10Y": 1.0, "30Y": -1.0, "2M": 3.0}}
FROM_6M = [f"tenor_change_bp.{t}" for t in ("6M", "1Y", "3Y", "10Y", "30Y")]


@pytest.mark.parametrize("sentence,scope,status", [
    ("Moves were ≤1 bp at every tenor from 6M outward [E1].", FROM_6M, "verified"),       # live false alarm
    ("Moves were ≤1 bp at every tenor [E1].", FROM_6M + ["tenor_change_bp.2M"], "mismatch"),   # 2M moved 3
    ("Yields moved no more than 1 bp from 6M to 30y [E1].", FROM_6M, "verified"),
    ("Yields moved between 0 bp and 1 bp from 6M to 30y [E1].", FROM_6M, "verified"),
    ("Yields moved between 0 bp and 2 bp from 6M to 30y [E1].", FROM_6M, "mismatch"),     # max is 1, not 2
])
def test_bounds_and_worded_ranges_cover_their_scope(sentence, scope, status):
    led = EvidenceLedger()
    led.record("get_curve_change", {}, FLAT_CURVE)
    n = len(extract_numbers(sentence))
    invoke, _ = invoke_responses({"numeric": [{"anchor": i, "field": "tenor_change_bp.6M", "scope": scope}
                                              for i in range(n)], "directional": [], "causal": []})
    findings, _ = verify_draft(sentence, led, invoke)
    assert {f.status for f in findings} == {status}


def test_descriptive_subject_of_asset_type_field_but_not_of_issuer_record(evidence):
    scenario = Claim("The risk-off scenario gives Treasuries +$17.58mm", 17.58, "usd_mm", "risk-off scenario",
                     None, ("E7",), "pnl_by_asset_type_usd_mm.treasury")
    assert verify_claim(scenario, evidence).status == "verified"
    issuer = Claim("Zeta widened 4.48 bp", 4.48, "bp", "Zeta Holdings", "up", ("E1",), "widest.change_bp")
    assert verify_claim(issuer, evidence).status == "mismatch"


@pytest.mark.parametrize("text,status", [("Credit spreads widened, a loss [E1].", "verified"),
                                         ("Credit spreads tightened, a loss [E1].", "mismatch")])
def test_credit_spread_direction_uses_the_net_of_basis_change(text, status):
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {"portfolio": {"spread_usd_mm": -0.67},
                                           "corp_spread_change_bp": {"net_of_treasury_basis": 2.1, "vs_cmt": -1.6}})
    evidence = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim(text, entity="credit spread", direction="up", cited_evidence=("E1",),
                  field="portfolio.spread_usd_mm", kind="direction")
    assert verify_claim(claim, evidence).status == status


def _mover_output():
    return {"by": "issuer", "measure": "MV-weighted z-spread change, net of the Treasury basis",
            "tightest": [{"issuer": "ORACLE", "z_spread_day0_bp": 383.8, "z_spread_day1_bp": 372.9,
                          "change_bp": -13.2, "spread_pnl_usd_mm": 0.093}],
            "2s10s": {"day0_bp": 15.0, "day1_bp": 14.0, "change_bp": -1.0}}


@pytest.mark.parametrize("line, status", [
    ("ORACLE tightened 13.2 bp to 372.9 bp [E1].", "mismatch"),          # net-of-basis change, raw level
    ("ORACLE tightened 13.2 bp from 383.8 bp to 372.9 bp [E1].", "mismatch"),
    ("2s10s flattened 1 bp to 14 bp [E1].", None),                        # same basis: no finding
    ("ORACLE tightened 13.2 bp; its z-spread is 372.9 bp [E1].", None),   # level given separately
])
def test_mixed_basis_change_joined_to_level(line, status):
    from fimon.verify.verifier import _mixed_basis

    found = _mixed_basis(line, [_mover_output()])
    assert [f.status for f in found] == ([status] if status else [])
    if status:
        assert "-10.9" in found[0].reason and "different bases" in found[0].reason


def _rank_values():
    from fimon.verify.verifier import _values

    movers = {"widest": [{"issuer": "JACKSON FINANCIAL", "change_bp": 16.4}, {"issuer": "JEFFERIES FINANCIAL", "change_bp": 12.0}],
              "tightest": [{"issuer": "ORACLE", "change_bp": -13.2}, {"issuer": "NATIONAL AUSTRALIA BANK", "change_bp": -3.9}]}
    hedge = {"key_rate_dv01_usd": {"5y": 80373.0, "10y": 84857.0, "20y": 171553.0, "30y": 168833.0}}
    return _values(movers) + _values(hedge)


@pytest.mark.parametrize("line, statuses", [
    ("CVS HEALTH is the most stressed: debt/EBITDA 6.97x [E1].", ["unsupported"]),
    ("Boeing and CVS are among the most stressed watchlist names [E1].", ["unsupported"]),
    ("ORACLE was the standout tightener at -13.2 bp [E1].", ["verified"]),
    ("NATIONAL AUSTRALIA BANK was the largest tightener [E1].", ["mismatch"]),
    ("The largest key-rate DV01 exposures are in the 20y and 30y [E1].", ["verified"]),
    ("The largest key-rate DV01 exposures are in the 10y and 30y [E1].", ["mismatch"]),
    # the superlative governs its own clause only
    ("ORACLE was the largest tightener, while JACKSON FINANCIAL widened 16.4 bp [E1].", ["verified"]),
    ("JACKSON FINANCIAL widened 16.4 bp, the largest move [E1].", []),          # no ranked phrase
])
def test_superlatives(line, statuses):
    from fimon.verify.verifier import _superlatives

    assert [f.status for f in _superlatives(line, _rank_values())] == statuses


def _curve_and_basis():
    from fimon.verify.verifier import _values

    curve = {"tenor_change_bp": {"1M": 0.0, "2M": 0.0, "3M": 1.0, "4M": 0.0, "6M": 1.0, "1Y": -1.0, "2Y": -4.0,
                                 "3Y": -3.0, "5Y": -5.0, "7Y": -4.0, "10Y": -5.0, "20Y": -5.0, "30Y": -4.0}}
    basis = {"treasury_basis_bp_by_maturity_y": {"0.949": 1.4, "1.637": 2.6, "2.594": 1.7, "3.888": 1.6,
                                                 "6.056": 1.7, "8.676": 1.8, "15.303": 3.0, "25.678": 2.9}}
    return {"E3": _values(curve), "E1": _values(basis)}


def _range_claims(sentence, lo, hi, cited, scope_field=""):
    from fimon.verify.claims import Claim

    low = Claim(sentence, value=lo, unit="bp", cited_evidence=cited, number=str(lo), range_part="low",
                direction="down", field=scope_field)
    high = Claim(sentence, value=hi, unit="bp", cited_evidence=cited, number=f"{hi} bp", range_part="high",
                 direction="down", field=scope_field)
    return low, high


@pytest.mark.parametrize("sentence, lo, hi, scope, status, needle", [
    # the writer's recurring error: the 3y fell 3, so 4–5 is false even if the extractor's scope is wrong
    ("CMT par yields fell 4–5 bp from 2y through 30y [E3].", 4, 5, ["tenor_change_bp.4M", "tenor_change_bp.2Y"],
     "mismatch", "3Y"),
    ("CMT par yields fell 3–5 bp from 2y through 30y [E3].", 3, 5, ["tenor_change_bp.1M"], "verified", ""),
    # two spans in one clause: the one after the range is its scope
    ("CMT par yields were unchanged to +1 bp at the front end (1M–6M) and fell 4–5 bp from 2y through 30y [E3].",
     4, 5, ["tenor_change_bp.4M"], "mismatch", "3Y"),
    ("CMT par yields were unchanged to +1 bp at the front end (1M–6M) and fell 3–5 bp from 2y through 30y [E3].",
     3, 5, ["tenor_change_bp.4M"], "verified", ""),
    # the extractor's scope too narrow: the text's span decides
    ("From 1y outward, yields fell 3–5 bp [E3].", 3, 5, ["tenor_change_bp.5Y", "tenor_change_bp.10Y"],
     "mismatch", "1Y"),
])
def test_range_scope_comes_from_the_named_tenor_span(sentence, lo, hi, scope, status, needle):
    from fimon.verify.verifier import verify_range

    low, high = _range_claims(sentence, lo, hi, ("E3",))
    found = verify_range(low, high, scope, _curve_and_basis())
    assert {f.status for f in found} == {status}
    assert needle in found[0].reason


def test_approximate_bucket_tenor_matches_the_nearest_bucket():
    from fimon.verify.claims import Claim
    from fimon.verify.verifier import _check

    ev = _curve_and_basis()["E1"]
    ok = Claim("x", value=1.4, unit="bp", entity="≈1y", number="1.4 bp", cited_evidence=("E1",))
    assert _check(ok, ev, ev, hinted=False).status == "verified"
    assert _check(replace(ok, entity="≈15y", value=3.0, number="3.0 bp"), ev, ev, hinted=False).status == "verified"
    assert _check(replace(ok, value=3.0, number="3.0 bp"), ev, ev, hinted=False).status == "mismatch"
    assert _check(replace(ok, entity="≈50y"), ev, ev, hinted=False).status == "mismatch"


@pytest.mark.parametrize("sentence, status", [
    ("CMT par yields were unchanged to +1 bp at the front end (1M–6M) [E3].", "verified"),
    ("Front-end rates were unchanged [E3].", "mismatch"),       # the run-8 miss stays caught
])
def test_group_unchanged_to_plus_one(sentence, status):
    from fimon.verify.claims import Claim
    from fimon.verify.verifier import verify_group

    claim = Claim(sentence, entity="front end", direction="flat", cited_evidence=("E3",), kind="direction")
    scope = [f"tenor_change_bp.{t}" for t in ("1M", "2M", "3M", "4M", "6M")]
    assert verify_group(claim, scope, _curve_and_basis()).status == status


def test_directional_item_without_direction_is_dropped_alone():
    from fimon.verify.claims import Extraction

    ex = Extraction.model_validate({"numeric": [], "causal": [], "directional": [
        {"sentence": 1, "field": "a", "direction": "down"}, {"sentence": 2, "field": "b", "direction": None},
        {"sentence": 3, "field": "c", "direction": "sideways"}]})
    assert [d.sentence for d in ex.directional] == [1]


def test_unknown_ids_are_dropped_one_by_one(caplog):
    from fimon.verify.claims import Extraction
    from fimon.verify.verifier import _drop_unknown_ids

    lines = ["Yields fell 5 bp [E3].", "Spreads widened [E1]."]
    ex = Extraction.model_validate({
        "numeric": [{"anchor": 0, "field": "a"}, {"anchor": 7, "field": "b"}],
        "directional": [{"sentence": 1, "direction": "up"}, {"sentence": 40, "direction": "down"}],
        "causal": [0, 99],
        "unparsed": [{"sentence": 55, "quantity": "widened"}, {"sentence": 66, "quantity": "nowhere"}, 1, 77]})
    with caplog.at_level("WARNING"):
        out = _drop_unknown_ids(ex, lines, n_anchors=1)
    assert [c.anchor for c in out.numeric] == [0]
    assert [c.sentence for c in out.directional] == [1]
    assert out.causal == [0]
    assert [u if isinstance(u, int) else (u.sentence, u.quantity) for u in out.unparsed] == [(1, "widened"), 1]
    assert "dropped 5 item(s)" in caplog.text and "directional sentence 40" in caplog.text


@pytest.mark.parametrize("sentence, entity, scope, status", [
    # live run 2026-12-11: a group scope that included the unchanged 4M, while the text names 2y-30y
    ("- Yields fell 3–5 bp from 2y through 30y; corporate spreads widened 2.3 bp net of basis [E3].", "yields",
     ["tenor_change_bp.4M", "tenor_change_bp.2Y", "tenor_change_bp.3Y", "tenor_change_bp.30Y"], "verified"),
    ("The belly and long end rallied 3–5 bp (2y through 30y); the front end was little changed at −1 bp to +1 bp "
     "(1M through 1y) [E3].", "belly and long end",
     ["tenor_change_bp.4M", "tenor_change_bp.2Y", "tenor_change_bp.3Y", "tenor_change_bp.30Y"], "verified"),
    # a false group claim stays caught when the span covers it
    ("Yields fell from 1y through 30y [E3].", "yields", ["tenor_change_bp.1Y", "tenor_change_bp.3M"], "verified"),
    ("Yields fell from 6M through 30y [E3].", "yields", ["tenor_change_bp.6M", "tenor_change_bp.2Y"], "mismatch"),
    # two spans and the entity doesn't pick one: the extractor's scope stands
    ("Yields fell (2y through 30y); rates rose (1M through 6M) [E3].", "rates",
     ["tenor_change_bp.4M", "tenor_change_bp.2Y"], "mismatch"),
])
def test_group_scope_comes_from_the_named_tenor_span(sentence, entity, scope, status):
    from fimon.verify.verifier import verify_group

    claim = Claim(sentence, entity=entity, direction="down", cited_evidence=("E3",), kind="direction")
    assert verify_group(claim, scope, _curve_and_basis()).status == status


def test_truncated_issuer_label_matches():
    from fimon.verify.verifier import _entity_key, _entity_matches

    entity = _entity_key("Charter Communications Operating")
    assert _entity_matches(entity, "CHARTER COMMUNICATIONS OPERATING L")
    assert not _entity_matches(_entity_key("Charter"), "CHARTER COMMUNICATIONS OPERATING L")
    assert not _entity_matches(_entity_key("Comcast Operating"), "CHARTER COMMUNICATIONS OPERATING L")


def test_tenor_in_brackets_binds_only_when_alone():
    from fimon.verify import wording

    assert wording.bound_tenor("little changed at −1 bp to ", " (1M thr") is None
    assert wording.bound_tenor("ranging from ", " (≈1y) t") == "≈1y"
    assert wording.bound_tenor("x ", " (10y) [") == "10y"


# Live run 2026-12-15 (Dec 11 data): tenor changes as the curve tool returned them
_DEC11_CURVE = dict(zip(["1M", "2M", "3M", "4M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"],
                        [0.0, 0.0, 1.0, 0.0, 1.0, -1.0, -4.0, -3.0, -5.0, -4.0, -5.0, -5.0, -4.0]))
_FRONT = [f"tenor_change_bp.{t}" for t in ("1M", "2M", "3M", "4M", "6M", "1Y", "2Y")]


@pytest.mark.parametrize("sentence, curve, status", [
    # the live false alarm: the 2y-30y span belongs to the other clause, and ±1 bp is "little changed"
    ("- Rates rallied –3 to –5 bp from 2y through 30y; front-end tenors were little changed [E3].", {}, "verified"),
    # plain "unchanged" stays exact: the 3M and 6M rose 1 bp
    ("- Rates rallied –3 to –5 bp from 2y through 30y; front-end tenors were unchanged [E3].", {}, "mismatch"),
    # "little changed" is not a licence: a 3 bp move at the front end still fails
    ("- Rates rallied –3 to –5 bp from 2y through 30y; front-end tenors were little changed [E3].", {"3M": 3.0}, "mismatch"),
    # without the other clause's span, the 2y stays in the extractor's front end and fails
    ("- Front-end tenors were little changed [E3].", {}, "mismatch"),
    # a hedge in another clause does not loosen this clause's plain "unchanged" (eval sentence)
    ("- CMT par yields barely moved; the 10y fell 5 bp, while the front-end tenors were unchanged [E3].",
     {"2Y": 0.0}, "mismatch"),
])
def test_front_end_group_excludes_other_clauses_span(sentence, curve, status):
    from fimon.verify.verifier import verify_group

    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": _DEC11_CURVE | curve})
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim(sentence, entity="Treasury front end", direction="flat", cited_evidence=("E1",), kind="direction")
    assert verify_group(claim, _FRONT, ev).status == status


@pytest.mark.parametrize("before, value, field, status", [
    # the live false alarm: extractor entity "Portfolio", but the words at the number name the asset type
    ("2.42mm, as Treasury gains (", 17.58, "pnl_by_asset_type_usd_mm.treasury", "verified"),
    ("than offset corporate losses (", -5.16, "pnl_by_asset_type_usd_mm.corporate", "verified"),
    # a portfolio claim on an asset-type number still fails
    ("A risk-off scenario costs the portfolio ", -5.16, "pnl_by_asset_type_usd_mm.corporate", "mismatch"),
    # the words name the other asset type: still fails
    ("2.42mm, as Treasury gains (", -5.16, "pnl_by_asset_type_usd_mm.corporate", "mismatch"),
    # the portfolio total is unaffected
    ("A risk-off scenario nets ", 12.42, "pnl_usd_mm", "verified"),
])
def test_asset_type_named_at_the_number_overrides_generic_entity(before, value, field, status):
    led = EvidenceLedger()
    led.record("run_scenario", {"name": "risk-off"},
               {"pnl_usd_mm": 12.42, "pnl_by_asset_type_usd_mm": {"treasury": 17.58, "corporate": -5.16}})
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim("A risk-off scenario nets +$12.42mm, as Treasury gains (+$17.58mm) more than offset "
                  "corporate losses (–$5.16mm) [E1].", value, "usd_mm", entity="Portfolio", field=field,
                  number=f"{value:+}", cited_evidence=("E1",), before=before)
    assert verify_claim(claim, ev).status == status


def test_little_changed_single_tenor():
    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": {"6M": 1.0, "10Y": -5.0}})
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = lambda text, tenor: verify_claim(Claim(text, entity=tenor, direction="flat", kind="direction",
                                                   field=f"tenor_change_bp.{tenor.upper()}", cited_evidence=("E1",)), ev).status
    assert claim("The 6m was little changed [E1].", "6m") == "verified"
    assert claim("The 6m was unchanged [E1].", "6m") == "mismatch"
    assert claim("The 10y was little changed [E1].", "10y") == "mismatch"
    assert claim("Yields barely moved, and the 6m was unchanged [E1].", "6m") == "mismatch"
    assert claim("The 10y fell, and the 6m was little changed [E1].", "6m") == "verified"


# --------------------------------------------------------------------------- live run 5 (2026-12-15)
def _run5_ledger():
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {"portfolio": {"total_usd_mm": 1.088, "curve_usd_mm": 2.909,
                                                         "basis_usd_mm": -1.558, "spread_usd_mm": -0.706}})
    led.record("calc", {}, {"label": "curve + basis", "expression": "curve + basis", "signed_value_usd_mm": 1.351,
                            "inputs": [{"symbol": "curve", "ref": "E1", "path": "portfolio.curve_usd_mm",
                                        "signed_value_usd_mm": 2.909}]})
    led.record("calc", {}, {"label": "spread share", "expression": "spread / total * 100", "signed_value_pct": -64.89,
                            "inputs": [{"symbol": "spread", "ref": "E1", "path": "portfolio.spread_usd_mm",
                                        "signed_value_usd_mm": -0.706}]})
    led.record("get_credit_watchlist", {}, {
        "rules": "debt/EBITDA > 4x, or EBIT/interest < 3x, or debt/EBITDA up > 1x YoY",
        "watchlist": [{"issuer": "CVS HEALTH", "debt_to_ebitda_x": 6.97, "interest_coverage_x": 1.49,
                       "debt_to_ebitda_change_yoy_x": 1.75},
                      {"issuer": "ORACLE", "debt_to_ebitda_x": 4.33, "interest_coverage_x": 4.48,
                       "debt_to_ebitda_change_yoy_x": 0.45}]})
    led.record("get_curve_change", {}, {"tenor_change_bp": _DEC11_CURVE, "change_range_bp": {
        "front_end": {"covers": "1M 2M 3M 4M 6M 1Y", "min_bp": -1.0, "max_bp": 1.0},
        "belly_and_long_end": {"covers": "2Y 3Y 5Y 7Y 10Y 20Y 30Y", "min_bp": -5.0, "max_bp": -3.0}}})
    return led


@pytest.mark.parametrize("draft, numeric, status", [
    # the hint names E1's total; the number is the calc result E2 the sentence also cites
    ("Net rates P&L was +$1.35mm [E1, E2].",
     [{"anchor": 0, "field": "portfolio.total_usd_mm", "entity": "portfolio net rates", "direction": "up"}], "verified"),
    ("Net rates P&L was +$1.45mm [E1, E2].",
     [{"anchor": 0, "field": "portfolio.total_usd_mm", "entity": "portfolio net rates", "direction": "up"}], "mismatch"),
    # the hint names a $mm field for a % claim
    ("Spread P&L was –64.89% of the total [E1, E3].",
     [{"anchor": 0, "field": "inputs.signed_value_usd_mm", "entity": "portfolio", "direction": "down"}], "verified"),
])
def test_wrong_field_hint_falls_back_to_the_other_cited_entries(draft, numeric, status):
    invoke, _ = invoke_responses({"numeric": numeric, "directional": [], "causal": []})
    findings, _ = verify_draft(draft, _run5_ledger(), invoke)
    assert [f.status for f in findings] == [status]


CVS = ("CVS HEALTH (debt/EBITDA 6.97x, coverage 1.49x) hits the debt/EBITDA > {t}x, EBIT/interest < 3x, "
       "and debt/EBITDA up > 1x YoY rules [E4].")


@pytest.mark.parametrize("threshold, status", [("4", "verified"), ("5", "mismatch")])
def test_rule_thresholds_are_checked_against_the_rule_text(threshold, status):
    fields = ["watchlist.debt_to_ebitda_x", "watchlist.interest_coverage_x", "watchlist.debt_to_ebitda_x",
              "watchlist.interest_coverage_x", "watchlist.debt_to_ebitda_change_yoy_x"]
    numeric = [{"anchor": i, "field": f, "entity": "CVS HEALTH",
                **({"scope": ["watchlist.interest_coverage_x"]} if i == 3 else {})} for i, f in enumerate(fields)]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": [], "causal": []})
    findings, _ = verify_draft(CVS.format(t=threshold), _run5_ledger(), invoke)
    assert [f.status for f in findings] == ["verified", "verified", status, "verified", "verified"]
    assert findings[3].reason == "A threshold quoted from the cited rule text"


@pytest.mark.parametrize("low, status", [("3", "verified"), ("4", "mismatch")])
def test_named_curve_segment_sets_the_scope(low, status):
    draft = (f"The belly-to-long-end of the Treasury curve rallied {low}–5 bp, with 5y and 10y each falling 5 bp; "
             "the front end was roughly flat [E5].")
    with_4m = ["tenor_change_bp.4M", "tenor_change_bp.2Y", "tenor_change_bp.10Y", "tenor_change_bp.30Y"]
    numeric = [{"anchor": 0, "field": "tenor_change_bp.3Y", "entity": "Treasury curve", "direction": "down", "scope": with_4m},
               {"anchor": 1, "field": "tenor_change_bp.5Y", "entity": "Treasury curve", "direction": "down", "scope": with_4m},
               {"anchor": 2, "field": "tenor_change_bp.5Y", "entity": "5y", "direction": "down"}]
    directional = [{"sentence": 0, "entity": "belly-to-long-end Treasury curve", "direction": "down", "scope": with_4m},
                   {"sentence": 0, "entity": "Treasury front end", "direction": "flat", "scope": with_4m}]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": directional, "causal": []})
    findings, _ = verify_draft(draft, _run5_ledger(), invoke)
    assert [f.status for f in findings[:2]] == [status, status]
    assert [f.status for f in findings[2:]] == ["verified"] * 3


def test_segment_clause_ignores_citation_digits():
    """Replay of run 5: the low end "3" of "rallied 3–5 bp" also matched the "[E3]" citation in
    the front-end clause, so two segments were named and the scope fell back to the extractor's."""
    from fimon.verify.verifier import _segment_scope, _segments

    segs = _segments({"E3": _run5_ledger().get("E5")["output"]})
    text = ("- The belly-to-long-end of the Treasury curve rallied 3–5 bp, with 5y and 10y each falling 5 bp; "
            "the front end was roughly flat [E3].")
    low = Claim(text, 3, None, entity="Treasury curve", number="3", cited_evidence=("E3",), range_part="low")
    assert _segment_scope(low, segs) == segs["belly_and_long_end"]


def test_offline_recheck_rescores_a_recorded_draft(tmp_path):
    """evals.recheck re-checks stored claim readings with the current code (no model calls)."""
    from evals.recheck import compare, recheck_all

    run = tmp_path / "runA"
    run.mkdir()
    led = _run5_ledger()
    led.save(run / "ledger.jsonl")
    text = CVS.format(t="4")
    base = {"text": text, "unit": "x", "cited_evidence": ["E4"], "kind": "numeric", "entity": "CVS HEALTH",
            "direction": None, "range_part": None, "after": ""}
    claims = [{**base, "number": "4x", "value": 4.0, "field": "watchlist.debt_to_ebitda_x", "before": "debt/EBITDA > ",
               "status": "mismatch", "reason": "The claimed value is outside the tolerance of the cited field"},
              {**base, "number": "6.97x", "value": 6.97, "field": "watchlist.debt_to_ebitda_x", "before": "(debt/EBITDA ",
               "status": "verified", "reason": "The cited field supports the claim"},
              {**base, "kind": "causal", "status": "unsupported", "reason": "judge said no"}]
    (run / "brief_run.json").write_text(json.dumps({"status": "blocked", "history": [{"claims": claims}]}))
    new = recheck_all(tmp_path)
    assert [s for s, _ in new["runA"][0]] == ["verified", "verified", "unsupported"]   # causal verdict kept
    old = {"runA": [[[c["status"], c["reason"]] for c in claims]]}
    changes = compare(old, json.loads(json.dumps(new)), tmp_path)
    assert [(c["number"], c["was"][0], c["now"][0]) for c in changes] == [("4x", "mismatch", "verified")]


# Live run 6 (2026-12-15): the extractor gave the front-end group no entity
LIVE6 = "- The belly-to-long-end of the curve rallied 3–5 bp across 2y through 30y; the front end was {} [E1]."


@pytest.mark.parametrize("wording_, curve, status, reason", [
    # the live sentence: false because the 1y fell 1 bp, and now failed for that reason (not the 2y)
    ("flat to slightly higher", {}, "mismatch", "1Y = -1.0 is outside 'flat to slightly higher"),
    ("flat to slightly higher", {"1Y": 0.0}, "verified", "between 0 and +1 bp"),
    ("little changed", {}, "verified", "within 1 bp"),
    ("unchanged", {}, "mismatch", "3M = 1.0 does not move flat"),
    # a plain "unchanged" elsewhere in the sentence keeps a subject-less claim exact
    ("little changed and the 2s10s unchanged", {}, "mismatch", "does not move flat"),
])
def test_group_without_entity_ignores_another_clauses_span(wording_, curve, status, reason):
    from fimon.verify.verifier import verify_group

    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": _DEC11_CURVE | curve})
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim(LIVE6.format(wording_), entity=None, direction="flat", cited_evidence=("E1",), kind="direction")
    finding = verify_group(claim, _FRONT, ev)
    assert finding.status == status and reason in finding.reason


def test_single_clause_span_still_overrides_a_wrong_scope():
    """One clause: the span is the group's even if the extracted scope is mostly outside it."""
    from fimon.verify.verifier import verify_group

    led = EvidenceLedger()
    led.record("get_curve_change", {}, {"tenor_change_bp": _DEC11_CURVE})
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = Claim("Yields fell from 2y through 30y [E1].", direction="down", cited_evidence=("E1",), kind="direction")
    assert verify_group(claim, _FRONT, ev).status == "verified"


def test_group_and_range_findings_record_their_scope(curve_ledger):
    """Run records keep the scope each group and range was checked over, so evals.recheck can
    re-check them offline (older records lack it)."""
    draft = "Yields fell 3–5 bp across the curve [E1]. The front end was little changed [E1]."
    numeric = [{"anchor": i, "field": "tenor_change_bp.2Y", "direction": "down", "scope": ALL_TENORS} for i in (0, 1)]
    directional = [{"sentence": 1, "entity": "front end", "direction": "flat",
                    "scope": ["tenor_change_bp.2Y", "tenor_change_bp.3Y"]}]
    invoke, _ = invoke_responses({"numeric": numeric, "directional": directional, "causal": []})
    findings, _ = verify_draft(draft, curve_ledger, invoke)
    reports = [f.report() for f in findings]
    assert reports[0]["scope"] == ALL_TENORS and reports[1]["scope"] == ALL_TENORS
    assert reports[2]["scope"] == ["tenor_change_bp.2Y", "tenor_change_bp.3Y"]
