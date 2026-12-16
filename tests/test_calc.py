"""calc: arithmetic over ledger references, with unit checks and provenance (no network)."""
import pytest

from fimon.agents import calc as C
from fimon.agents.ledger import EvidenceLedger, GuardStop, RunGuard
from fimon.agents.tools import Toolbox, calc, provenance
from fimon.verify.claims import Claim
from fimon.verify.verifier import _values, verify_claim
from tests.test_agents import state  # noqa: F401  (module fixture)


@pytest.fixture
def led():
    led = EvidenceLedger()
    led.record("get_pnl_attribution", {}, {
        "portfolio": {"total_usd_mm": 1.088, "curve_usd_mm": 2.909, "basis_usd_mm": -1.558, "spread_usd_mm": -0.706},
        "treasury_basis_bp_by_maturity_y": {"0.5": -0.4, "2.0": -1.6, "10.0": -2.1}})
    led.record("get_curve_change", {}, {"tenor_change_bp": {"1Y": 0.0, "2Y": -3.0, "10Y": -4.4, "30Y": 1.2}})
    led.record("get_credit_watchlist", {}, {"watchlist": [
        {"issuer": "ORACLE", "debt_to_ebitda_x": 4.9}, {"issuer": "INTEL", "debt_to_ebitda_x": None}]})
    led.record("get_portfolio_summary", {}, {"dv01_usd": 651000.0, "market_value_usd_mm": 1010.1})
    return led


def run(led, expression, unit, **inputs):
    refs = {k: {"ref": r, "path": p} for k, (r, p) in inputs.items()}
    return calc(led, expression, refs, unit, "test figure")


def test_resolve_longest_keys_indexes_and_wildcards(led):
    out = led.get("E1")["output"]
    assert C.resolve(out, "treasury_basis_bp_by_maturity_y.0.5") == (-0.4, ["treasury_basis_bp_by_maturity_y", "0.5"])
    wl = led.get("E3")["output"]
    assert C.resolve(wl, "watchlist[0].issuer")[0] == "ORACLE"
    assert C.resolve(wl, "watchlist[*].issuer")[0] == ["ORACLE", "INTEL"]
    assert C.resolve(wl, "watchlist[-1].debt_to_ebitda_x")[0] is None
    for bad in ("watchlist[5].issuer", "watchlist.issuer", "nope", "watchlist[x]"):
        with pytest.raises(C.CalcError):
            C.resolve(wl, bad)


def test_differences_shares_counts_and_units(led):
    r = run(led, "curve + basis", "usd_mm", curve=("E1", "portfolio.curve_usd_mm"), basis=("E1", "portfolio.basis_usd_mm"))
    assert r["signed_value_usd_mm"] == 1.351 and r["inputs"][0] == {   # P&L in, P&L out: signed
        "symbol": "curve", "ref": "E1", "path": "portfolio.curve_usd_mm", "signed_value_usd_mm": 2.909}
    share = run(led, "s / t * 100", "pct", s=("E1", "portfolio.spread_usd_mm"), t=("E1", "portfolio.total_usd_mm"))
    assert share["signed_value_pct"] == round(-0.706 / 1.088 * 100, 2)
    assert run(led, "count_neg(t)", "count", t=("E2", "tenor_change_bp"))["value"] == 2
    assert run(led, "count(w)", "count", w=("E3", "watchlist[*].issuer"))["value"] == 2
    assert run(led, "min(t)", "bp", t=("E2", "tenor_change_bp"))["signed_value_bp"] == -4.4
    with pytest.raises(C.CalcError, match="not usd, usd_mm or usd_bn"):     # $k has no unit
        run(led, "d / 1000", "usd", d=("E4", "dv01_usd"))
    assert run(led, "m * 1e6", "usd", m=("E4", "market_value_usd_mm"))["value_usd"] == 1010100000
    assert run(led, "d / 1e6", "usd_mm", d=("E4", "dv01_usd"))["value_usd_mm"] == 0.651
    assert run(led, "b / 100", "pct", b=("E2", "tenor_change_bp.10Y"))["signed_value_pct"] == -0.04
    assert run(led, "a / b", "x", a=("E1", "portfolio.curve_usd_mm"), b=("E1", "portfolio.total_usd_mm"))["signed_value_x"] == 2.67
    assert "value_bp" in run(led, "abs(b)", "bp", b=("E2", "tenor_change_bp.10Y"))        # a magnitude: unsigned


@pytest.mark.parametrize("expression, unit, why", [
    ("curve + dv01", "usd_mm", "cannot add"),            # $mm + $
    ("curve * curve", "usd_mm", "cannot multiply"),
    ("curve", "bp", "gives usd_mm, not bp"),              # mislabelled unit
    ("curve + 0.5", "usd_mm", "constant 0.5 not allowed"),  # typed-in number
    ("curve.real", "usd_mm", "not allowed"),              # attribute access
    ("__import__('os')", "usd_mm", "not allowed"),
    ("curve ** 2", "usd_mm", "not allowed"),
    ("curve / 0", "usd_mm", "division by zero"),
    ("t", "bp", "is a list"),
    ("sum(w)", "x", "labels or missing"),                # list holds a null
    ("x + 1", "usd_mm", "unknown name"),
    ("1 + 1", "count", "only constants"),
    ("round(curve, 7)", "usd_mm", "digits"),
    ("curve +", "usd_mm", "not a valid expression"),
])
def test_rejects_unsafe_or_ill_typed_expressions(led, expression, unit, why):
    with pytest.raises(C.CalcError, match=why):
        run(led, expression, unit, curve=("E1", "portfolio.curve_usd_mm"), dv01=("E4", "dv01_usd"),
            t=("E2", "tenor_change_bp"), w=("E3", "watchlist[*].debt_to_ebitda_x"))


def test_rejects_unknown_refs_and_bad_names(led):
    with pytest.raises(C.CalcError, match="no evidence entry E9"):
        run(led, "a", "usd_mm", a=("E9", "x"))
    with pytest.raises(C.CalcError, match="identifier"):
        run(led, "sum", "usd_mm", sum=("E1", "portfolio.total_usd_mm"))


def test_toolbox_records_calc_with_provenance_and_its_own_budget(state):
    g = RunGuard(1.0, 5.0, max_tool_calls=2, max_calc_calls=2)
    tb = Toolbox(state, EvidenceLedger(), g)
    att = tb.call("get_pnl_attribution", {})
    assert att["evidence_id"] == "E1"
    e1 = tb.ledger.get("E1")
    assert e1["source"].startswith("iShares") and e1["as_of"] == f"{state.prev} to {state.as_of}"
    args = {"expression": "a - b", "unit": "usd_mm", "label": "curve minus basis",
            "inputs": {"a": {"ref": "E1", "path": "portfolio.curve_usd_mm"},
                       "b": {"ref": "E1", "path": "portfolio.basis_usd_mm"}}}
    res = tb.call("calc", args)
    p = att["output"]["portfolio"]
    assert res["output"]["signed_value_usd_mm"] == round(p["curve_usd_mm"] - p["basis_usd_mm"], 3)
    e2 = tb.ledger.get("E2")
    assert e2["source"] == "computed by calc from E1" and e2["as_of"] == e1["as_of"]
    assert "error" in tb.call("calc", {**args, "expression": "a + 7"})        # error, not evidence
    assert tb.call("calc", {**args, "expression": "a + b"})["error"].startswith("calc budget")
    assert len(tb.ledger.entries) == 2 and g.n_calc_calls == 2 and g.n_tool_calls == 1
    tb.call("get_curve_change", {})                     # data tools keep their own budget
    with pytest.raises(GuardStop, match="repeated"):
        tb.call("get_curve_change", {})


def test_provenance_by_tool(state):
    led = EvidenceLedger()
    assert provenance(state, led, "get_curve_change", {}, {})["source"].startswith("US Treasury")
    assert provenance(state, led, "get_portfolio_summary", {}, {})["as_of"] == state.as_of.isoformat()
    cred = provenance(state, led, "get_issuer_fundamentals", {}, {"fiscal_year_end": "2025-12-31"})
    assert cred["source"].startswith("SEC XBRL") and cred["as_of"].endswith("fiscal year ending 2025-12-31")


def test_writer_sees_provenance_but_verifier_reads_only_output(led):
    led.record("calc", {}, {"label": "x", "expression": "a", "value_usd_mm": 1.351}, {"source": "computed", "as_of": "d"})
    assert '"source":"computed","as_of":"d"' in led.for_prompt()
    assert [v.field for v in _values(led.get("E5")["output"])] == ["value_usd_mm"]


def test_a_cited_calc_result_verifies(led):
    out = run(led, "curve + basis", "usd_mm", curve=("E1", "portfolio.curve_usd_mm"), basis=("E1", "portfolio.basis_usd_mm"))
    led.record("calc", {}, out)
    n = run(led, "count_neg(t)", "count", t=("E2", "tenor_change_bp"))
    led.record("calc", {}, n)
    evidence = {e["id"]: _values(e["output"]) for e in led.entries}
    ok = Claim("Curve and basis together added $1.35mm", 1.35, "usd_mm", entity="curve and basis", cited_evidence=("E5",))
    assert verify_claim(ok, evidence).status == "verified"
    assert verify_claim(Claim("added $1.45mm", 1.45, "usd_mm", cited_evidence=("E5",)), evidence).status == "mismatch"
    assert verify_claim(Claim("2 tenors fell", 2, "count", cited_evidence=("E6",)), evidence).status == "verified"
    assert verify_claim(Claim("3 tenors fell", 3, "count", cited_evidence=("E6",)), evidence).status == "mismatch"
    # inputs are echoed with their units, so the components verify from the calc entry too
    assert verify_claim(Claim("curve $2.91mm", 2.91, "usd_mm", cited_evidence=("E5",)), evidence).status == "verified"


def test_evidence_index_line_shows_calc_and_source():
    from fimon.cli import _evidence_line
    line = _evidence_line({"id": "E7", "tool": "calc", "source": "computed by calc from E1", "as_of": "2026-12-11",
                           "args": {"expression": "a - b", "label": "curve minus basis", "inputs": {}}})
    assert line == "- **E7** `calc: a - b` (curve minus basis): computed by calc from E1; as of 2026-12-11"
    old = _evidence_line({"id": "E1", "tool": "get_hedge", "args": {}})     # entries saved before provenance
    assert old == "- **E1** `get_hedge()`"


def test_calc_result_belongs_to_the_record_its_inputs_come_from():
    led = EvidenceLedger()
    led.record("get_issuer_fundamentals", {}, {"issuer": "ORACLE CORP", "ticker": "ORCL",
               "metrics": {"debt_to_ebitda": {"value_x": 4.9}}, "prior_metrics": {"debt_to_ebitda": {"value_x": 4.0}}})
    led.record("get_issuer_fundamentals", {}, {"issuer": "INTEL CORP", "ticker": "INTC",
               "metrics": {"debt_to_ebitda": {"value_x": 3.1}}})
    led.record("get_pnl_attribution", {}, {"by_sector": {"Banking": {"spread_usd_mm": -0.2, "total_usd_mm": 0.4}}})
    ora = run(led, "a - b", "x", a=("E1", "metrics.debt_to_ebitda.value_x"), b=("E1", "prior_metrics.debt_to_ebitda.value_x"))
    assert ora["issuer"] == "ORACLE CORP" and ora["ticker"] == "ORCL" and ora["value_x"] == 0.9
    led.record("calc", {}, ora)                                                     # E4
    mixed = run(led, "a - b", "x", a=("E1", "metrics.debt_to_ebitda.value_x"), b=("E2", "metrics.debt_to_ebitda.value_x"))
    assert "issuer" not in mixed                                                    # two issuers: no record
    bank = run(led, "s / t * 100", "pct", s=("E3", "by_sector.Banking.spread_usd_mm"), t=("E3", "by_sector.Banking.total_usd_mm"))
    assert bank["sector"] == "Banking"
    assert C.record_labels(led.get("E1")["output"], "metrics") == {}                # an object: many values
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = lambda who, cites: verify_claim(
        Claim(f"{who} debt/EBITDA rose 0.9x", 0.9, "x", entity=who, cited_evidence=cites), ev).status
    assert claim("Oracle", ("E4",)) == "verified"
    assert claim("Intel", ("E4",)) == "mismatch"            # wrong company no longer passes
    assert claim("Oracle", ("E1", "E4")) == "verified"      # citing the record too no longer fails


def test_direction_on_a_signed_calc_result_cited_with_its_source(led):
    """Live run 2026-12-15: "...reduced the net rates gain to +$1.35mm [E1, E11]" failed because
    the direction kept only E1's signed fields and the calc value was not one of them."""
    led.record("calc", {}, run(led, "curve + basis", "usd_mm", curve=("E1", "portfolio.curve_usd_mm"),
                               basis=("E1", "portfolio.basis_usd_mm")))
    ev = {e["id"]: _values(e["output"]) for e in led.entries}
    claim = lambda v, d, cites: verify_claim(Claim("net rates gain", v, "usd_mm", entity="Portfolio", direction=d,
                                                   field="E5.value_usd_mm", cited_evidence=cites), ev).status
    assert claim(1.35, "up", ("E1", "E5")) == "verified"
    assert claim(1.35, "down", ("E1", "E5")) == "mismatch"          # the sign is still checked
    assert claim(2.91, "up", ("E5",)) == "verified"                  # an echoed input keeps its sign
