import pytest
from pptx import Presentation

from fimon.report import slide
from tests.test_agents import state  # noqa: F401  (module-scoped synthetic engine state)

BRIEF = """# Daily portfolio brief: 2026-12-11

**Summary**

- Total P&L was +$1.09mm [E1].
- CMT par yields fell 3–5 bp from 2y through 30y [E3, E1].
- ORACLE tightened 13.2 bp [E4].
- A fourth bullet [E2].

**P&L**

Body text [E1].
"""


def _run(status="published", bad_sentence=None):
    claims = [{"sentence": "Total P&L was +$1.09mm [E1].", "status": "verified"},
              {"sentence": "ORACLE tightened 13.2 bp [E4].", "status": "verified"}]
    if bad_sentence:
        claims.append({"sentence": bad_sentence, "status": "mismatch"})
    return {"run_id": "abc123", "status": status, "claims": claims}


def test_takeaways_are_verified_summary_bullets_without_citations():
    assert slide.takeaways(BRIEF, _run()) == ["Total P&L was +$1.09mm.",
                                              "CMT par yields fell 3–5 bp from 2y through 30y.",
                                              "ORACLE tightened 13.2 bp."]
    # a bullet with a failed claim is skipped; a blocked brief gives none
    assert "ORACLE tightened 13.2 bp." not in slide.takeaways(BRIEF, _run(bad_sentence="ORACLE tightened 13.2 bp [E4]."))
    assert slide.takeaways(BRIEF, _run(status="blocked")) == []
    assert slide.takeaways(None, None) == []


def test_slide_numbers_come_from_the_tools(state):  # noqa: F811
    from fimon.agents import tools as T

    data = slide.slide_data(state, BRIEF, _run(), footer="Run health: x")
    pnl = T.get_pnl_attribution(state)["portfolio"]["total_usd_mm"]
    assert data["tiles"][0] == ("Day P&L", slide._money_mm(pnl))
    risk_off = T.run_scenario(state, name="risk-off")
    assert ("risk-off", slide._signed(risk_off["pnl_usd_mm"]), slide._signed(risk_off["pnl_of_mv_pct"]) + "%") \
        in data["scenarios"]
    assert [k for k, _ in data["hedge"]] == list(T.get_hedge(state)["bucket_short_face_usd_mm"])
    assert len(data["takeaways"]) == 3 and "run abc123" in data["source"]


def test_slide_builds_and_says_when_there_are_no_verified_takeaways(state, tmp_path):  # noqa: F811
    path = slide.build(slide.slide_data(state, None, None), tmp_path / "summary.pptx")
    text = " ".join(sh.text_frame.text for sh in Presentation(path).slides[0].shapes if sh.has_text_frame)
    assert "No verified takeaways" in text and "Daily portfolio brief" in text
    names = {sh.name for sh in Presentation(path).slides[0].shapes}
    assert {"Scenarios", "Movers", "Takeaways", "Run health"} <= names


@pytest.mark.parametrize("x, out", [(1.088, "+$1.09mm"), (-0.706, "−$0.71mm"), (0.0, "$0.00mm")])
def test_money_format(x, out):
    assert slide._money_mm(x) == out


def test_long_issuer_names_are_shortened():
    assert slide._short("PRESIDENT AND FELLOWS OF HARVARD C") == "PRESIDENT AND FELLOWS OF…"
    assert slide._short("ORACLE") == "ORACLE"
