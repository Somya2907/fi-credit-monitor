import json
from datetime import date

from fimon.monitoring import freshness, health, runlog

META = {"2026-12-10": {"holdings_as_of": "2026-12-10", "curve_date": "2026-12-10"},
        "2026-12-11": {"holdings_as_of": "2026-12-11", "curve_date": "2026-12-11"}}
D0, D1 = date(2026, 12, 10), date(2026, 12, 11)


def test_freshness_is_quiet_when_inputs_line_up():
    # Friday's close read on Monday morning is one business day old: normal.
    assert freshness.check(META, D1, D0, run_on=date(2026, 12, 14)) == []


def test_freshness_flags_curve_holdings_mismatch_age_span_and_missing_credit():
    meta = {**META, "2026-12-11": {"holdings_as_of": "2026-12-11", "curve_date": "2026-12-10"}}
    w = freshness.check(meta, D1, date(2026, 12, 8), run_on=date(2026, 12, 16), credit_available=False)
    text = " | ".join(w)
    assert "Treasury curve dated 2026-12-10 but holdings dated 2026-12-11" in text
    assert "3 business days old" in text
    assert "changes span 3 business days" in text
    assert "credit fundamentals were not computed" in text
    assert "2026-12-08: no snapshot metadata" in text


def test_freshness_flags_a_snapshot_holding_another_days_holdings():
    meta = {**META, "2026-12-11": {"holdings_as_of": "2026-12-10", "curve_date": "2026-12-10"}}
    assert any("holds holdings as of 2026-12-10" in w for w in freshness.check(meta, D1, D0, D1))


def _run(**kw):
    run = {"run_id": "abc", "date": "2026-12-11", "prev": "2026-12-10", "status": "published",
           "model": "m", "verifier_model": "v", "latency_s": 107.75, "revisions": 1,
           "tool_errors": [], "claims": [{"status": "verified"}] * 23 + [{"status": "mismatch"}],
           "guard": {"n_tool_calls": 7, "n_llm_calls": 5, "cost_usd": 0.0412, "tokens_in": 100,
                     "tokens_out": 10, "cache_read": 0, "events": []},
           "data_check": {"as_of": "2026-12-11", "warnings": []}}
    run.update(kw)
    return run


def test_footer_format():
    assert health.footer(_run(), "2026-12-11") == (
        "Run health: 7 tool calls · $0.04 · 108s · 0 failures · verifier 23/24 · data as of 12/11 close")
    run = _run(tool_errors=[{"tool": "x"}], guard={**_run()["guard"], "events": ["cost cap reached"]})
    assert "2 failures" in health.footer(run, "2026-12-11", ["curve is stale"])
    assert health.footer(run, "2026-12-11", ["curve is stale"]).endswith("1 data warning")


def test_runlog_records_imports_once_and_summarises(tmp_path):
    with runlog.connect(tmp_path / "runs.sqlite") as con:
        runlog.record(con, _run(run_at="2026-12-14T07:53:00+00:00"), source="reports/2026-12-11")
        f = tmp_path / "r2" / "brief_run.json"
        f.parent.mkdir()
        f.write_text(json.dumps(_run(run_id="def", status="blocked", latency_s=150.0)))
        (f.parent / "ledger.jsonl").write_text(json.dumps({"id": "E1", "timestamp": "2026-12-14T07:15:41+00:00"}) + "\n")
        assert runlog.import_runs(con, [f]) == 1
        assert runlog.import_runs(con, [f]) == 0                       # already logged
        assert con.execute("SELECT run_at FROM runs WHERE run_id='def'").fetchone()[0] == "2026-12-14T07:15:41+00:00"
        s = runlog.summary(con)
        assert (s["runs"], s["published"], s["blocked"]) == (2, 1, 1)
        assert s["verifier_pass_rate"] == round(46 / 48, 3)
        assert s["latency_s_p50"] == round((107.75 + 150.0) / 2, 2)
        assert "run_at (UTC)" in runlog.table(con)


def test_graph_config_carries_trace_metadata():
    from fimon.agents.graph import RECURSION_LIMIT, run_config

    cfg = run_config({"run_id": "abc", "as_of": "2026-12-11"})
    assert cfg["recursion_limit"] == RECURSION_LIMIT and cfg["run_name"] == "daily-brief"
    assert "as_of:2026-12-11" in cfg["tags"] and cfg["metadata"]["run_id"] == "abc"
    assert run_config()["tags"] == ["fimon", "daily-brief"]
