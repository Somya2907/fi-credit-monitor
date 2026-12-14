"""Dashboard API and server: read-only, JSON-safe, localhost, no path escapes."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from fimon.verify.claims import extract_numbers
from fimon.web import api
from fimon.web.server import make_server


def _claim(sentence, index, **kw):
    """A numeric claim as the run record stores it, from the verifier's own parser."""
    a = extract_numbers(sentence)[index]
    return {"text": sentence, "number": a.number, "before": a.before, "kind": "numeric", "status": "verified", **kw}


@pytest.fixture
def reports(tmp_path):
    d0, d1 = tmp_path / "2026-12-10", tmp_path / "2026-12-11"
    d0.mkdir(); d1.mkdir(); (tmp_path / "evals").mkdir(); (tmp_path / "notes").mkdir()
    (d0 / "fund_level_check.json").write_text(json.dumps({"as_of": "2026-12-10", "x": 1}))
    (d0 / "validation_summary.json").write_text(json.dumps({"match_rate_pct": 87.8}))
    (d1 / "risk_report.json").write_text('{"summary": {"dv01": 651414.4, "bad": NaN}}')
    (d1 / "validation_detail.csv").write_text(
        "cusip,fund,asset_type,maturity,ytm_ours_pct,ytm_ishares_pct,ytm_err_bp,mod_dur_ours,mod_dur_ishares,dur_err_y,explanation,note\n"
        "A1,LQD,corporate,2031-03-01,5.1,5.6,-47.1,5,5,0.04,unexplained,\n"
        "B2,LQD,corporate,2031-03-01,5.1,5.1,0.1,5,5,0.0,match,\n")
    sentence = "The 2s10s slope compressed 1 bp to 14 bp; 5s30s widened 1 bp to 53 bp [E3]."
    md = f"# Brief\n\n{sentence}\n"
    (d1 / "brief.md").write_text(md)
    run = {"run_id": "r1", "status": "published", "claims": [_claim(sentence, 2), _claim(sentence, 0)],
           "guard": {"cost_usd": 0.5, "n_tool_calls": 3}, "history": [{"claims": [], "failures": [{"problem": "x"}]}]}
    (d1 / "brief_run.json").write_text(json.dumps(run))
    (d1 / "ledger.jsonl").write_text(json.dumps({"id": "E3", "tool": "get_curve_change", "output": {"v": float("nan")}}) + "\n")
    return tmp_path


def test_clean_replaces_non_finite_numbers():
    assert api.clean({"a": float("nan"), "b": [float("inf"), 1.5], "c": "x"}) == {"a": None, "b": [None, 1.5], "c": "x"}


def test_dates_newest_first_and_only_date_folders(reports):
    out = api.dates(reports)
    assert [d["date"] for d in out] == ["2026-12-11", "2026-12-10"]
    assert out[0]["has"]["risk"] and out[0]["has"]["brief"] and not out[0]["has"]["changes"]
    assert out[1]["has"] == {**{k: False for k in out[1]["has"]}, "validation": True}


def test_day_is_json_safe_and_finds_prior_fund_check(reports):
    day = api.day(reports, "2026-12-11")
    json.dumps(day, allow_nan=False)
    assert day["risk"]["summary"] == {"dv01": 651414.4, "bad": None}
    assert day["fund_check"]["as_of"] == "2026-12-10"           # one business day behind holdings
    assert [r["cusip"] for r in day["unexplained"]] == ["A1"]
    assert day["brief_status"]["claims_verified"] == 2


def test_day_rejects_bad_and_missing_dates(reports):
    with pytest.raises(ValueError):
        api.day(reports, "../secrets")
    with pytest.raises(FileNotFoundError):
        api.day(reports, "2020-01-01")


def test_anchor_spans_place_repeated_numbers_by_parser_context(reports):
    b = api.brief(reports, "2026-12-11")
    md = b["markdown"]
    first, second = md.index("compressed 1 bp") + len("compressed "), md.index("widened 1 bp") + len("widened ")
    by_claim = {i: s for s in b["spans"] for i in s["claims"]}
    assert by_claim[0]["start"] == second         # claim 0 is the 5s30s move (3rd anchor)
    assert by_claim[1]["start"] == first          # claim 1 is the 2s10s move (1st anchor)
    assert all(md[s["start"]:s["end"]] == "1 bp" for s in b["spans"])


def test_anchor_spans_without_before_follow_claim_order():
    sentence = "Moved 1 bp then 1 bp [E1]."
    claims = [{"text": sentence, "number": "1 bp"}, {"text": sentence, "number": "1 bp"}]
    spans = api.anchor_spans(sentence, claims)
    assert [s["claims"] for s in spans] == [[0], [1]]


def test_brief_reads_ledger_and_history(reports):
    b = api.brief(reports, "2026-12-11")
    assert b["ledger"][0]["output"] == {"v": None}
    assert b["history"][0]["failures"] == [{"problem": "x"}]
    assert api.brief(reports, "2026-12-10") is None


def test_runs_without_a_log(tmp_path):
    assert api.runs(tmp_path / "runs.sqlite") == {"rows": [], "summary": {"runs": 0}}


def test_evals_table_matches_run_all():
    from evals import run_all
    assert [r["value"] for r in api.evals()["table"]] == [v for _, v, _ in run_all.rows()]


@pytest.fixture
def server(reports, tmp_path):
    srv = make_server(reports, tmp_path / "runs.sqlite", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown(); srv.server_close()


def _get(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


def test_server_routes(server):
    code, ctype, body = _get(server + "/api/dates")
    assert code == 200 and ctype == "application/json" and json.loads(body)[0]["date"] == "2026-12-11"
    assert _get(server + "/api/day/2026-12-11")[0] == 200
    assert _get(server + "/api/day/not-a-date")[0] == 400
    assert _get(server + "/api/brief/2026-12-10")[0] == 404
    assert _get(server + "/api/nope")[0] == 404
    code, ctype, body = _get(server + "/")
    assert code == 200 and ctype.startswith("text/html") and b"app.js" in body


def test_server_does_not_serve_files_outside_static(server):
    req = urllib.request.Request(server + "/../../cli.py")
    assert _get(req.full_url)[0] == 404
    assert _get(server + "/%2e%2e/%2e%2e/cli.py")[0] == 404


def test_server_listens_on_localhost_by_default(reports, tmp_path):
    srv = make_server(reports, tmp_path / "runs.sqlite", port=0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()
