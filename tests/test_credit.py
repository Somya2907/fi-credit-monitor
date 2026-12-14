"""Credit layer: issuer mapping, XBRL fundamentals with provenance, watchlist flags."""
import json
from pathlib import Path

import pandas as pd
import pytest

from fimon.credit.fundamentals import NA, credit_flags, issuer_fundamentals
from fimon.credit.issuers import coverage, load_overrides, map_issuers, normalise_title

FIX = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------------- cached companyfacts
@pytest.fixture(scope="module")
def mrk():
    """Merck's real companyfacts (SEC, public domain), trimmed to the tags we use."""
    return json.loads((FIX / "companyfacts_MRK_trimmed.json").read_text())


def _val(facts, tag, end):
    xs = [x for x in facts["facts"]["us-gaap"][tag]["units"]["USD"]
          if x["end"] == end and x["form"].startswith("10-K")
          and (not x.get("start") or x["start"][:4] == str(int(end[:4]) - 1) or x["start"][5:] == "01-01")]
    return max(xs, key=lambda x: x["filed"])["val"]


def _walk(m):
    """Every metric dict holding a number, including nested components."""
    if isinstance(m, dict):
        if isinstance(m.get("value"), (int, float)):
            yield m
        for v in m.values():
            yield from _walk(v)
    elif isinstance(m, list):
        for v in m:
            yield from _walk(v)


def test_merck_fallbacks_and_values(mrk):
    f = issuer_fundamentals(mrk)
    assert f["status"] == "ok" and f["fiscal_year_end"] == "2025-12-31"
    assert f["prior_fiscal_year_end"] == "2024-12-31"
    m, end = f["metrics"], "2025-12-31"
    # Merck reports no operating income: EBIT = pre-tax income + interest expense
    assert m["ebit"]["basis"] == "pre-tax income + interest"
    pti = _val(mrk, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", end)
    intr = _val(mrk, "InterestExpenseNonoperating", end)
    assert m["ebit"]["value"] == pytest.approx(pti + intr)
    # no combined D&A tag: depreciation + amortization of intangibles
    assert m["d_and_a"]["tag_used"] == "Depreciation + AmortizationOfIntangibleAssets"
    # Merck tags an explicit total, which is used; it agrees with the components rule
    # (noncurrent + DebtCurrent) to rounding, supporting that rule for other filers
    assert m["total_debt"]["tag_used"] == "DebtLongtermAndShorttermCombinedAmount"
    assert m["total_debt"]["value"] == pytest.approx(_val(mrk, "LongTermDebtNoncurrent", end)
                                                     + _val(mrk, "DebtCurrent", end), rel=0.005)
    stripped = json.loads(json.dumps(mrk))
    del stripped["facts"]["us-gaap"]["DebtLongtermAndShorttermCombinedAmount"]
    d = issuer_fundamentals(stripped)["metrics"]["total_debt"]
    assert d["tag_used"] == "LongTermDebtNoncurrent + DebtCurrent"
    assert d["value"] == pytest.approx(m["total_debt"]["value"], rel=0.005)
    assert m["debt_to_ebitda"]["value"] == pytest.approx(m["total_debt"]["value"] / m["ebitda"]["value"])
    assert m["interest_expense"]["basis"] == "interest expense"


def test_every_number_has_provenance(mrk):
    f = issuer_fundamentals(mrk)
    nums = list(_walk(f["metrics"])) + list(_walk(f["prior_metrics"]))
    assert len(nums) > 20
    for m in nums:
        for k in ("tag_used", "fiscal_period", "filed", "accession"):
            assert m.get(k), (k, m)


def _resolve(fund, path):
    x = fund
    for part in path.split("."):
        x = x[part]
    return x


def test_flag_and_change_values_trace_to_sourced_metrics():
    # every number a flag or YoY change shows must be re-derivable from metrics that carry provenance
    f = issuer_fundamentals(_base(InterestExpense=[_fact(10, FY25[1], FY25[0]), _fact(4, FY24[1], FY24[0])]))
    m, pm, ch = f["metrics"], f["prior_metrics"], f["changes"]
    for k in ("debt_to_ebitda", "interest_coverage"):
        assert ch[f"{k}_change"]["derived"] == f"metrics.{k} - prior_metrics.{k}"
        assert ch[f"{k}_change"]["value"] == pytest.approx(m[k]["value"] - pm[k]["value"])
    for k in ("total_debt", "ebitda", "net_debt"):
        assert ch[f"{k}_change_pct"]["value"] == pytest.approx((m[k]["value"] / pm[k]["value"] - 1) * 100)
    reasons = credit_flags(f, financial=False)["reasons"]
    assert reasons
    for r in reasons:
        assert r["value"] == _resolve(f, r["source"])["value"], r


# --------------------------------------------------------------------------- synthetic edge cases
def _fact(val, end, start=None, filed="2026-02-01", accn="0000-26-1", form="10-K", fy=2025):
    d = {"val": val, "end": end, "filed": filed, "accn": accn, "form": form, "fy": fy, "fp": "FY"}
    return d | ({"start": start} if start else {})


def _co(**tags):
    return {"cik": 1, "entityName": "TEST CO", "facts": {"us-gaap": {
        t: {"units": {"USD": v}} for t, v in tags.items()}}}


FY25, FY24 = ("2025-01-01", "2025-12-31"), ("2024-01-01", "2024-12-31")


def _base(**extra):
    tags = dict(
        NetIncomeLoss=[_fact(10, FY25[1], FY25[0]), _fact(9, FY24[1], FY24[0])],
        OperatingIncomeLoss=[_fact(20, FY25[1], FY25[0]), _fact(18, FY24[1], FY24[0])],
        DepreciationDepletionAndAmortization=[_fact(5, FY25[1], FY25[0]), _fact(5, FY24[1], FY24[0])],
        DebtLongtermAndShorttermCombinedAmount=[_fact(100, FY25[1]), _fact(60, FY24[1])],
        CashAndCashEquivalentsAtCarryingValue=[_fact(10, FY25[1]), _fact(10, FY24[1])],
    )
    tags.update(extra)
    return _co(**tags)


def test_stopped_tag_is_not_borrowed_from_an_older_year():
    # Apple-style: InterestExpense tagged for FY2024 only. FY2025 must be "not available".
    f = issuer_fundamentals(_base(InterestExpense=[_fact(3, FY24[1], FY24[0])]))
    assert f["metrics"]["interest_expense"]["value"] == NA
    assert f["metrics"]["interest_coverage"]["value"] == NA
    assert f["prior_metrics"]["interest_coverage"]["value"] == pytest.approx(18 / 3)


def test_restated_value_uses_latest_filing_and_comparatives_match_by_end_date():
    # FY2024 operating income appears in the FY2024 10-K (fy 2024) and, restated, as a
    # comparative in the FY2025 10-K (fy 2025). The restated, later-filed value wins.
    f = issuer_fundamentals(_base(OperatingIncomeLoss=[
        _fact(20, FY25[1], FY25[0]),
        _fact(18, FY24[1], FY24[0], filed="2025-02-01", fy=2024),
        _fact(17, FY24[1], FY24[0], filed="2026-02-01", fy=2025)]))
    assert f["prior_metrics"]["ebit"]["value"] == 17
    assert f["prior_metrics"]["ebit"]["filed"] == "2026-02-01"


def test_quarterly_and_10q_values_ignored():
    f = issuer_fundamentals(_base(InterestExpense=[
        _fact(1, FY25[1], "2025-10-01"),                       # a quarter inside a 10-K
        _fact(4, FY25[1], FY25[0], form="10-Q")]))             # wrong form
    assert f["metrics"]["interest_expense"]["value"] == NA


def test_interest_proxy_is_labelled():
    f = issuer_fundamentals(_base(InterestPaidNet=[_fact(4, FY25[1], FY25[0])]))
    assert f["metrics"]["interest_expense"]["basis"] == "cash interest paid (proxy)"
    assert f["metrics"]["interest_coverage"]["value"] == pytest.approx(5.0)


def test_debt_from_components_without_double_counting():
    tags = dict(DebtLongtermAndShorttermCombinedAmount=[],
                LongTermDebt=[_fact(50, FY25[1])],              # includes current maturities
                LongTermDebtCurrent=[_fact(5, FY25[1])],
                CommercialPaper=[_fact(3, FY25[1])])
    d = issuer_fundamentals(_base(**tags))["metrics"]["total_debt"]
    assert d["value"] == 53 and d["tag_used"] == "LongTermDebt + CommercialPaper"
    tags["LongTermDebtNoncurrent"] = [_fact(45, FY25[1])]
    d = issuer_fundamentals(_base(**tags))["metrics"]["total_debt"]
    assert d["value"] == 53 and d["cross_check_LongTermDebt"] == 50


def test_flags_thresholds():
    # debt 100 / EBITDA 25 = 4.0x (not > 4); prior 60 / 23 = 2.6x -> up 1.4x: flagged
    f = issuer_fundamentals(_base(InterestExpense=[_fact(10, FY25[1], FY25[0]), _fact(4, FY24[1], FY24[0])]))
    fl = credit_flags(f, financial=False)
    rules = {r["rule"] for r in fl["reasons"]}
    assert rules == {"debt/EBITDA up > 1x YoY", "EBIT/interest < 3x"}     # 20/10 = 2.0x
    assert fl["watchlist"] is True and fl["status"] == "ok"


def test_negative_ebitda_is_not_meaningful_and_flagged():
    f = issuer_fundamentals(_base(OperatingIncomeLoss=[_fact(-20, FY25[1], FY25[0]), _fact(18, FY24[1], FY24[0])]))
    assert f["metrics"]["debt_to_ebitda"]["value"] == "not meaningful"
    assert any(r["rule"] == "EBITDA <= 0" for r in credit_flags(f, False)["reasons"])


def test_financials_and_ifrs_filers_are_excluded_not_estimated():
    assert credit_flags(issuer_fundamentals(_base()), financial=True)["watchlist"] is None
    ifrs = issuer_fundamentals({"cik": 2, "entityName": "X AG", "facts": {"ifrs-full": {}, "dei": {}}})
    assert ifrs["status"].startswith(NA) and "IFRS" in ifrs["status"]
    assert credit_flags(ifrs, False)["watchlist"] is None


# --------------------------------------------------------------------------- issuer mapping
SEC = [{"cik": 1, "ticker": "ACME", "title": "ACME CORP /DE/"},
       {"cik": 2, "ticker": "BETA", "title": "Beta Industries, Inc."},
       {"cik": 3, "ticker": "CITI-ADR", "title": "Gamma Bank,N.A./ADR"},
       {"cik": 4, "ticker": "PARENT", "title": "Parent Holdings Inc"}]


def _issuers(*names):
    return pd.DataFrame({"issuer": names, "weight_pct": range(len(names), 0, -1), "n_bonds": 1,
                         "sector": ["Technology"] * (len(names) - 1) + ["Banking"]})


def test_override_wins_and_unmapped_override_is_reported():
    ov = pd.DataFrame([{"issuer_key": "SUB FUNDING", "cik": 4, "ticker": "PARENT", "sec_title": "Parent Holdings Inc",
                        "relationship": "parent", "financial": False, "verified": "x", "note": "subsidiary"},
                       {"issuer_key": "MYSTERY", "cik": None, "ticker": "", "sec_title": "",
                        "relationship": "unmapped", "financial": False, "verified": "x", "note": "not confirmed"}]
                      ).astype({"cik": "Int64"}).set_index("issuer_key")
    m = map_issuers(_issuers("SUB FUNDING", "MYSTERY", "ACME", "BETA INDUSTRIE", "GAMMA BANK"), SEC, ov).set_index("issuer")
    assert m.loc["SUB FUNDING", "cik"] == 4 and m.loc["SUB FUNDING", "method"] == "override (hand-checked)"
    assert pd.isna(m.loc["MYSTERY", "cik"]) and m.loc["MYSTERY", "method"] == "unmapped (override)"
    assert m.loc["ACME", "method"] == "auto-exact (unchecked)" and m.loc["ACME", "cik"] == 1
    assert m.loc["BETA INDUSTRIE", "method"] == "auto-fuzzy (unchecked)"
    assert m.loc["GAMMA BANK", "method"] == "unmapped"          # ADR vehicle never matched
    assert bool(m.loc["GAMMA BANK", "financial"])                # Banking sector
    cov = coverage(m.reset_index(), top_n=2)
    assert cov["unmapped_top_n"][0]["issuer"] == "MYSTERY"


def test_normalise_title():
    assert normalise_title("BANK OF AMERICA CORP /DE/") == "BANK OF AMERICA"
    assert normalise_title("Meta Platforms, Inc.") == "META PLATFORMS"


def test_override_file_is_well_formed():
    ov = load_overrides()
    assert ov.index.is_unique and len(ov) >= 40
    mapped = ov[ov.cik.notna()]
    assert (mapped.cik > 0).all() and mapped.sec_title.str.len().gt(0).all()
    assert set(ov.relationship) <= {"same entity", "parent", "unmapped"}
    assert ov.loc[ov.cik.isna(), "note"].str.len().gt(0).all()    # every unmapped row says why
