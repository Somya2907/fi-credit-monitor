"""Agent layer: tools, evidence ledger, run guards and the graph,
driven by a scripted chat model (no network, no API key)."""
import json
import time

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from fimon.agents.graph import _cache_last_block, generate_brief
from fimon.agents.ledger import CostCapExceeded, EvidenceLedger, GuardStop, RunGuard
from fimon.agents.state import build_state
from fimon.agents.tools import TOOLS, Toolbox, tool_schemas
from fimon.engine.risk import STANDARD_SCENARIOS
from tests.test_attribution import D0, D1, SPECS0, day1_specs, shifted
from tests.test_engine import PAR

PAR1 = shifted(PAR, -4)
CREDIT = {
    "as_of": "2026-12-11", "top_n": 40,
    "rules": {"watchlist": "debt/EBITDA > 4x, or EBIT/interest < 3x", "financials": "banks excluded"},
    "summary": {"not_available": {"GAMMA": "not available: no us-gaap facts"}},
    "issuers": [{
        "issuer": "ACME", "ticker": "ACM", "sec_title": "ACME CORP", "relationship": "same entity",
        "weight_pct": 1.5, "z_spread_bp": 120.4, "financial": False,
        "flags": {"watchlist": True, "reasons": [{"rule": "debt/EBITDA > 4x", "value": 4.5,
                                                  "source": "metrics.debt_to_ebitda"}]},
        "fundamentals": {
            "status": "ok", "fiscal_year_end": "2025-12-31", "prior_fiscal_year_end": "2024-12-31",
            "metrics": {"total_debt": {"value": 45e9, "tag_used": "LongTermDebt", "fiscal_period": "FY ending 2025-12-31",
                                       "filed": "2026-02-01", "accession": "0000-26-1"},
                        "debt_to_ebitda": {"value": 4.5, "tag_used": "total debt / EBITDA",
                                           "fiscal_period": "FY ending 2025-12-31", "filed": "2026-02-01",
                                           "accession": "0000-26-1"},
                        "interest_coverage": {"value": 5.0, "tag_used": "EBIT / interest"},
                        "interest_expense": {"value": 2e9, "basis": "interest expense"}},
            "prior_metrics": {}, "changes": {"debt_to_ebitda_change": {"value": 0.3, "derived": "x"}}}}],
}


@pytest.fixture(scope="module")
def state():
    s1 = day1_specs(PAR1, {"C1": 12, "C2": -8})
    return build_state(D0, SPECS0, PAR, D1, s1, PAR1, {"GOVT": 5e6, "LQD": 9e6},
                       flagged_ids={"C2"}, credit=CREDIT, data={"note": "synthetic"})


def box(state, **guard_kw):
    g = RunGuard(1.0, 5.0, **guard_kw)
    return Toolbox(state, EvidenceLedger(), g), g


# --------------------------------------------------------------------------- tools + ledger
ARGS = {
    "get_portfolio_summary": {}, "get_pnl_attribution": {"by": "sector"},
    "top_spread_movers": {"by": "issuer", "n": 3}, "get_curve_change": {},
    "run_scenario": {"name": "rates +100bp"}, "get_hedge": {},
    "get_relative_value": {"peer_group": "sector"}, "get_credit_watchlist": {},
    "get_issuer_fundamentals": {"issuer": "acm"},
    "calc": {"expression": "curve + basis", "unit": "usd_mm", "label": "curve plus basis P&L",
             "inputs": {"curve": {"ref": "E2", "path": "portfolio.curve_usd_mm"},
                        "basis": {"ref": "E2", "path": "portfolio.basis_usd_mm"}}},
}


def test_every_tool_returns_plain_json_and_is_recorded(state):
    tb, g = box(state)
    assert set(ARGS) == set(TOOLS)
    for name, args in ARGS.items():
        res = tb.call(name, args)
        assert "error" not in res, (name, res)
        json.dumps(res["output"])                    # no numpy / date objects
    ids = [e["id"] for e in tb.ledger.entries]
    assert ids == [f"E{i}" for i in range(1, len(ARGS) + 1)]
    e = tb.ledger.entries[0]
    assert set(e) == {"id", "run_id", "tool", "args", "output", "source", "as_of", "timestamp"}
    assert e["run_id"] == tb.ledger.run_id and g.n_tool_calls == len(ARGS) - 1 and g.n_calc_calls == 1


def test_tool_numbers_come_from_the_engine(state):
    tb, _ = box(state)
    att = tb.call("get_pnl_attribution", {})["output"]["portfolio"]
    tot = state.attribution.totals()
    assert att["total_usd_mm"] == round(tot["total"] / 1e6, 3)
    assert att["spread_usd_mm"] == round(tot["spread"] / 1e6, 3)
    mv = tb.call("top_spread_movers", {"by": "issuer"})["output"]
    assert [r["issuer"] for r in mv["widest"]] == ["ACME"] and mv["widest"][0]["change_bp"] == pytest.approx(12, abs=0.1)
    assert mv["tightest"][0]["n_data_flags"] == 1          # C2 flagged as pricing-time
    cc = tb.call("get_curve_change", {})["output"]
    assert cc["tenor_change_bp"]["10Y"] == pytest.approx(-4)


def test_scenarios_match_the_engine_and_single_tenor_is_parallel(state):
    tb, _ = box(state)
    named = tb.call("run_scenario", {"name": "rates +100bp"})["output"]
    assert "pnl_of_mv_pct" in named          # units at the end of key names (the verifier reads them)
    eng = state.portfolio.run_scenario(STANDARD_SCENARIOS[0])
    assert named["pnl_usd_mm"] == round(eng["pnl"] / 1e6, 2)
    one = tb.call("run_scenario", {"rate_shifts_bp": {"10": 100}})["output"]
    assert one["pnl_usd_mm"] == named["pnl_usd_mm"]
    spread = tb.call("run_scenario", {"spread_shift_pct": 30})["output"]
    assert spread["pnl_by_asset_type_usd_mm"]["treasury"] == 0 and spread["pnl_usd_mm"] < 0


def test_bad_arguments_and_unknown_issuer_are_errors_not_evidence(state):
    tb, _ = box(state)
    assert "error" in tb.call("run_scenario", {"name": "rates +100bp", "spread_shift_pct": 30})
    assert "error" in tb.call("run_scenario", {"rate_shifts_bp": {"50": 10}})
    assert "error" in tb.call("top_spread_movers", {"by": "rating"})
    assert "error" in tb.call("get_issuer_fundamentals", {"issuer": "nobody"})
    assert "error" in tb.call("get_relative_value", {"sector": "Crypto"})
    assert "error" in tb.call("no_such_tool", {})
    assert tb.ledger.entries == [] and len(tb.errors) == 6


def test_credit_tools_without_credit_report(state):
    from dataclasses import replace
    tb, _ = box(replace(state, credit=None))
    assert tb.call("get_credit_watchlist", {})["error"].startswith("ValueError: not available")


def test_tool_schemas_cover_every_tool():
    names = [s["function"]["name"] for s in tool_schemas()]
    assert names == list(TOOLS) and all(s["function"]["description"] for s in tool_schemas())
    rs = next(s for s in tool_schemas() if s["function"]["name"] == "run_scenario")["function"]["parameters"]
    assert {"name", "rate_shifts_bp", "spread_shift_pct"} <= set(rs["properties"])


# --------------------------------------------------------------------------- guards
def test_repeated_call_stops_the_monitor(state):
    tb, g = box(state)
    tb.call("get_curve_change", {})
    tb.call("top_spread_movers", {"by": "sector"})
    with pytest.raises(GuardStop, match="repeated"):
        tb.call("get_curve_change", {})
    assert len(tb.ledger.entries) == 2 and g.events


def test_tool_call_budget(state):
    tb, g = box(state, max_tool_calls=3)
    for n in (1, 2, 3):
        tb.call("top_spread_movers", {"n": n})
    with pytest.raises(GuardStop, match="budget"):
        tb.call("top_spread_movers", {"n": 4})


def test_cost_cap():
    g = RunGuard(price_in_per_mtok=10.0, price_out_per_mtok=30.0, cost_cap_usd=0.25)
    g.add_usage(AIMessage("x", usage_metadata={"input_tokens": 10_000, "output_tokens": 1_000,
                                               "total_tokens": 11_000}))
    assert g.cost_usd == pytest.approx(0.13)
    g.before_llm()
    g.add_usage(AIMessage("x", usage_metadata={"input_tokens": 10_000, "output_tokens": 1_000,
                                               "total_tokens": 11_000}))
    assert g.cost_usd == pytest.approx(0.26)
    with pytest.raises(CostCapExceeded):
        g.before_llm()


@pytest.mark.parametrize("writes", [{"cache_creation": 2_000},
                                    {"cache_creation": 0, "ephemeral_5m_input_tokens": 2_000}])
def test_cached_tokens_are_priced_as_part_of_total_input(writes):
    g = RunGuard(5.0, 25.0, cache_read_multiplier=0.1, cache_write_multiplier=1.25)
    usage = {"input_tokens": 10_000, "output_tokens": 1_000, "total_tokens": 11_000,
             "input_token_details": {"cache_read": 7_000, **writes}}
    g.add_usage(AIMessage("x", usage_metadata=usage), "monitor")
    assert g.cost_usd == pytest.approx(0.046)
    report = g.report()
    assert report["tokens_in"] == 10_000
    assert report["llm_calls"] == [{"stage": "monitor", "tokens_in": 10_000, "tokens_out": 1_000,
                                    "cache_read": 7_000, "cache_creation": 2_000, "cost_usd": 0.046}]


def test_each_call_is_priced_at_its_own_models_rates():
    from fimon.agents.llm import LLMConfig
    g = RunGuard(5.0, 25.0, cost_cap_usd=0.25)
    sonnet = LLMConfig("bedrock:sonnet", 3.0, 15.0, cache_read_multiplier=0.1, cache_write_multiplier=1.25)
    msg = AIMessage("x", usage_metadata={"input_tokens": 10_000, "output_tokens": 1_000, "total_tokens": 11_000})
    g.add_usage(msg, "writer")
    g.add_usage(msg, "claim_extraction", sonnet)
    assert g.cost_usd == pytest.approx(0.075 + 0.045)
    calls = g.report()["llm_calls"]
    assert [c["cost_usd"] for c in calls] == [0.075, 0.045]
    assert "model" not in calls[0] and calls[1]["model"] == "bedrock:sonnet"


def test_tool_timeout(state):
    slow = dict(TOOLS, get_curve_change=(TOOLS["get_curve_change"][0], lambda st: time.sleep(2) or {}))
    tb = Toolbox(state, EvidenceLedger(), RunGuard(1, 1), timeout_s=0.2, tools=slow)
    assert "timed out" in tb.call("get_curve_change", {})["error"]
    assert "error" not in tb.call("top_spread_movers", {})      # a fresh worker serves the next call


# --------------------------------------------------------------------------- graph
class ScriptedChatModel(BaseChatModel):
    """Returns the given messages in order; bind_tools is a no-op."""
    responses: list
    requests: list = []
    i: int = 0

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        self.requests.append(messages)
        msg = self.responses[self.i]
        self.i += 1
        if isinstance(msg, Exception):
            raise msg
        return ChatResult(generations=[ChatGeneration(message=msg)])


U = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}


def call(name, args, cid):
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def monitor_turns():
    return [AIMessage("", tool_calls=[call("get_pnl_attribution", {}, "a"), call("get_curve_change", {}, "b")],
                      usage_metadata=U),
            AIMessage("- P&L driven by the curve [E1, E2]", usage_metadata=U)]


def draft_for(state, wrong=False):
    tb, _ = box(state)
    tot = tb.call("get_pnl_attribution", {})["output"]["portfolio"]["total_usd_mm"]
    x = tot * 1.5 + 1 if wrong else tot
    return f"**Summary**\n- Total P&L was ${x:.3f}mm [E1].\n- The 10y fell 4bp [E2]."


def verified_turn(draft, *, single_curve_claim=False):
    numeric = [{"anchor": 0, "field": "portfolio.total_usd_mm"}] if not single_curve_claim else []
    numeric.append({"anchor": len(numeric), "field": "tenor_change_bp.10Y", "entity": "10y", "direction": "down"})
    extraction = {"numeric": numeric, "directional": [], "causal": []}
    return [AIMessage(draft, usage_metadata=U), AIMessage(json.dumps(extraction), usage_metadata=U)]


def run(state, responses, *, prompt_caching=False, **guard_kw):
    model = ScriptedChatModel(responses=responses)
    g = RunGuard(1.0, 5.0, **guard_kw)
    tb = Toolbox(state, EvidenceLedger(), g)
    return generate_brief(model, tb, g, D1, D0, prompt_caching=prompt_caching), tb, model


def test_verifier_model_does_extraction_at_its_own_prices(state):
    from fimon.agents.llm import LLMConfig
    draft = draft_for(state)
    writer = ScriptedChatModel(responses=monitor_turns() + verified_turn(draft)[:1])
    checker = ScriptedChatModel(responses=verified_turn(draft)[1:])
    g = RunGuard(1.0, 5.0)
    tb = Toolbox(state, EvidenceLedger(), g)
    cheap = LLMConfig("bedrock:checker", 0.5, 2.5)
    res = generate_brief(writer, tb, g, D1, D0, verifier_model=checker, verifier_pricing=cheap)
    assert res["status"] == "published" and writer.i == 3 and checker.i == 1
    calls = res["guard"]["llm_calls"]
    assert [c["stage"] for c in calls][-1] == "claim_extraction" and calls[-1]["model"] == "bedrock:checker"
    assert res["guard"]["cost_usd"] == pytest.approx(3 * 0.002 + 0.001)


def test_graph_publishes_a_cited_brief(state):
    res, tb, _ = run(state, monitor_turns() + verified_turn(draft_for(state)))
    assert res["status"] == "published" and res["revisions"] == 0
    assert [e["tool"] for e in tb.ledger.entries] == ["get_pnl_attribution", "get_curve_change"]
    assert "[E1]" in res["draft"] and res["monitor_notes"].startswith("- P&L")
    assert res["guard"]["n_llm_calls"] == 4 and res["guard"]["tokens_in"] == 4000
    assert [claim["status"] for claim in res["claims"]] == ["verified", "verified"]


def test_graph_revises_then_publishes(state):
    res, _, _ = run(state, monitor_turns() + verified_turn(draft_for(state, wrong=True)) +
                    verified_turn(draft_for(state)))
    assert res["status"] == "published" and res["revisions"] == 1
    assert res["history"][0]["failures"] and not res["history"][1]["failures"]


def test_graph_blocks_after_two_revisions(state):
    bad = verified_turn(draft_for(state, wrong=True)) * 3
    res, _, model = run(state, monitor_turns() + bad)
    assert res["status"] == "blocked" and res["revisions"] == 2 and res["failures"]
    assert model.i == 8


def test_graph_blocks_a_cited_explanation_that_fails_entailment(state):
    draft = "The curve rallied because of the jobs report [E2]."
    extraction = {"numeric": [], "directional": [], "causal": [0]}
    judge = {"judgments": [{"id": 0, "supported": False, "reason": "Curve data contain no jobs report."}]}
    turn = [AIMessage(draft, usage_metadata=U), AIMessage(json.dumps(extraction), usage_metadata=U),
            AIMessage(json.dumps(judge), usage_metadata=U)]
    res, _, _ = run(state, monitor_turns() + turn * 3)
    assert res["status"] == "blocked" and res["revisions"] == 2
    assert res["failures"] == [{"sentence": draft, "number": None, "status": "unsupported",
                                 "problem": "Curve data contain no jobs report."}]


def test_graph_repeated_call_stops_monitor_and_still_writes(state):
    turns = [AIMessage("", tool_calls=[call("get_curve_change", {}, "a")], usage_metadata=U),
             AIMessage("", tool_calls=[call("get_curve_change", {}, "b"), call("get_hedge", {}, "c")],
                       usage_metadata=U)]
    turns += verified_turn("The 10y fell 4bp [E1].", single_curve_claim=True)
    res, tb, _ = run(state, turns)
    assert res["status"] == "published" and len(tb.ledger.entries) == 1      # get_hedge not run
    assert any("repeated" in e for e in res["guard"]["events"])


def test_graph_aborts_on_cost_cap(state):
    big = {"input_tokens": 200_000, "output_tokens": 0, "total_tokens": 200_000}
    res, _, _ = run(state, [AIMessage("", tool_calls=[call("get_curve_change", {}, "a")], usage_metadata=big)],
                    cost_cap_usd=0.10)
    assert res["status"].startswith("aborted: cost cap") and res["draft"] is None


@pytest.mark.parametrize("wrong,expected", [(False, "published"), (True, "blocked")])
def test_graph_keeps_paid_writer_draft_when_extraction_crosses_cap(state, wrong, expected):
    draft = draft_for(state, wrong=wrong)
    res, _, model = run(state, monitor_turns() + verified_turn(draft), cost_cap_usd=0.007)
    assert res["status"] == expected and res["draft"] == draft
    assert res["history"] == [{"draft": draft, "failures": res["failures"], "claims": res["claims"]}]
    assert bool(res["failures"]) == wrong
    assert res["revisions"] == 0 and model.i == 4
    assert res["guard"]["cost_usd"] == pytest.approx(0.008)
    if wrong:
        assert res["stop_reason"].startswith("cost cap reached")


def test_graph_keeps_writer_draft_when_budget_stops_verification(state):
    draft = draft_for(state)
    res, _, model = run(state, monitor_turns() + [AIMessage(draft, usage_metadata=U)],
                        cost_cap_usd=0.005)
    assert res["status"] == "blocked" and res["draft"] == draft and model.i == 3
    assert res["failures"][0]["problem"] == "Cost cap stopped claim extraction"


def test_graph_keeps_draft_and_findings_when_revision_request_fails(state):
    draft = draft_for(state, wrong=True)
    res, _, _ = run(state, monitor_turns() + verified_turn(draft) + [TimeoutError("request timed out")])
    assert res["status"] == "blocked" and res["draft"] == draft
    assert res["stop_reason"] == "revision model request failed (TimeoutError)"
    assert res["failures"][0]["status"] == "mismatch"


def test_graph_marks_the_monitor_tail_and_reuses_writer_evidence(state):
    res, _, model = run(state, monitor_turns() + verified_turn(draft_for(state, wrong=True)) +
                        verified_turn(draft_for(state)), prompt_caching=True)
    assert res["status"] == "published"
    first, second, writer, _, revision, _ = model.requests
    assert first[-1].content[-1]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(second[1].content, str)  # original conversation is untouched
    assert isinstance(second[-1], ToolMessage)
    assert second[-1].content[-1]["cache_control"] == {"type": "ephemeral"}
    assert writer[1].content == revision[1].content
    assert writer[1].content[-1]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(revision[-1].content, str)


# --------------------------------------------------------------------------- config + rendering
def test_config_requires_model_and_prices(monkeypatch):
    import fimon.data.sources  # noqa: F401  (loads .env first, so the deletes below stick)
    from fimon.agents.llm import ConfigError, LLMConfig
    monkeypatch.delenv("LLM_COST_CAP_USD", raising=False)
    monkeypatch.setenv("LLM_MODEL", "")
    with pytest.raises(ConfigError, match="LLM_MODEL"):
        LLMConfig.from_env()
    monkeypatch.setenv("LLM_MODEL", "openai:some-model")
    monkeypatch.delenv("LLM_PRICE_IN_PER_MTOK", raising=False)
    with pytest.raises(ConfigError, match="cost cap"):
        LLMConfig.from_env()
    monkeypatch.setenv("LLM_PRICE_IN_PER_MTOK", "1")
    monkeypatch.setenv("LLM_PRICE_OUT_PER_MTOK", "4")
    monkeypatch.setenv("LLM_TEMPERATURE", "none")
    cfg = LLMConfig.from_env()
    assert cfg.temperature is None and cfg.cost_cap_usd == 0.25


def test_verifier_config_is_optional_and_priced_separately(monkeypatch):
    from fimon.agents.llm import ConfigError, LLMConfig
    monkeypatch.setenv("LLM_TIMEOUT_S", "60")
    monkeypatch.setenv("LLM_COST_CAP_USD", "0.5")
    monkeypatch.delenv("VERIFIER_LLM_MODEL", raising=False)
    assert LLMConfig.verifier_from_env() is None
    monkeypatch.setenv("VERIFIER_LLM_MODEL", "bedrock:global.anthropic.claude-sonnet-4-6")
    monkeypatch.delenv("VERIFIER_LLM_PRICE_IN_PER_MTOK", raising=False)
    with pytest.raises(ConfigError, match="VERIFIER_LLM_PRICE_IN_PER_MTOK"):
        LLMConfig.verifier_from_env()
    monkeypatch.setenv("VERIFIER_LLM_PRICE_IN_PER_MTOK", "3")
    monkeypatch.setenv("VERIFIER_LLM_PRICE_OUT_PER_MTOK", "15")
    monkeypatch.delenv("VERIFIER_LLM_TIMEOUT_S", raising=False)
    v = LLMConfig.verifier_from_env()
    assert (v.model, v.price_in_per_mtok, v.price_out_per_mtok) == ("bedrock:global.anthropic.claude-sonnet-4-6", 3, 15)
    assert v.timeout_s == 60 and v.cost_cap_usd == 0.5 and v.cache_read_multiplier == 0.1
    monkeypatch.setenv("VERIFIER_LLM_TIMEOUT_S", "120")
    assert LLMConfig.verifier_from_env().timeout_s == 120


def test_rendered_brief_has_evidence_index_and_blocked_banner(state):
    from fimon.cli import render_brief
    bad = verified_turn(draft_for(state, wrong=True)) * 3
    res, tb, _ = run(state, monitor_turns() + bad)
    md = render_brief(state, tb.ledger, res)
    assert md.startswith(f"# Daily portfolio brief: {D1}") and "Not published (blocked)" in md
    assert f"- **E1** `get_pnl_attribution()`: iShares" in md and f"as of {D0} to {D1}" in md
    assert "Failed checks:" in md
    assert "Run health: " in md and "data as of" in md and "Data check" not in md
    md = render_brief(state, tb.ledger, {**res, "data_check": {"as_of": str(D1), "warnings": ["curve is stale"]}})
    assert "> **Data check:** Curve is stale." in md and md.rstrip().endswith("1 data warning*")


def test_bedrock_model_uses_the_anthropic_bedrock_client(monkeypatch):
    from anthropic import AnthropicBedrock
    from fimon.agents.llm import ConfigError, LLMConfig, make_chat_model
    cfg = LLMConfig("bedrock:global.anthropic.claude-opus-4-6-v1", 5.0, 25.0, timeout_s=30)
    monkeypatch.delenv("AWS_BEARER_TOKEN_BEDROCK", raising=False)
    monkeypatch.delenv("BEDROCK_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="AWS_BEARER_TOKEN_BEDROCK"):
        make_chat_model(cfg)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "test-token")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    m = make_chat_model(cfg)
    assert m.model == "global.anthropic.claude-opus-4-6-v1" and m.temperature == 0
    assert isinstance(m.client, AnthropicBedrock) and m.client.timeout == 30
    response = AIMessage("", tool_calls=[call("get_hedge", {}, "a")])
    result = _cache_last_block(ToolMessage(content="hedge evidence", tool_call_id="a"))
    payload = m._get_request_payload([response, result])
    assert "cache_control" not in payload
    block = payload["messages"][-1]["content"][-1]
    assert block["type"] == "tool_result" and block["cache_control"] == {"type": "ephemeral"}


def test_claude_cache_multipliers_can_be_configured(monkeypatch):
    from fimon.agents.llm import LLMConfig
    monkeypatch.setenv("LLM_MODEL", "bedrock:some-model")
    monkeypatch.setenv("LLM_PRICE_IN_PER_MTOK", "5")
    monkeypatch.setenv("LLM_PRICE_OUT_PER_MTOK", "25")
    monkeypatch.delenv("LLM_CACHE_READ_MULTIPLIER", raising=False)
    monkeypatch.delenv("LLM_CACHE_WRITE_MULTIPLIER", raising=False)
    defaults = LLMConfig.from_env()
    assert defaults.prompt_caching
    assert (defaults.cache_read_multiplier, defaults.cache_write_multiplier) == (0.1, 1.25)
    monkeypatch.setenv("LLM_CACHE_READ_MULTIPLIER", "0.2")
    monkeypatch.setenv("LLM_CACHE_WRITE_MULTIPLIER", "1.5")
    cfg = LLMConfig.from_env()
    assert (cfg.cache_read_multiplier, cfg.cache_write_multiplier) == (0.2, 1.5)
