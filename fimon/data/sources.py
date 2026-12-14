"""Loaders for the four free, real data sources.

1. US Treasury Daily Par Yield Curve  (home.treasury.gov XML feed, no key)
2. iShares fund holdings: LQD (IG corporates) and GOVT (Treasuries)
3. FRED: ICE BofA US corporate OAS indices by rating (fredgraph CSV, no key)
4. SEC EDGAR XBRL companyfacts (issuer fundamentals; needs a User-Agent with contact email)

Raw downloads are written under data/raw/<YYYY-MM-DD>/ and are git-ignored:
the providers' terms do not allow redistribution, so the repo ships code only.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
SEC_UA = os.getenv("SEC_USER_AGENT", "fi-credit-monitor research contact@example.com")


def _get(url: str, ua: str = BROWSER_UA, retries: int = 3, **kw) -> requests.Response:
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, headers={"User-Agent": ua, "Accept": "*/*"}, timeout=30, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:  # retry with backoff
            last = e
            time.sleep(2 ** i)
    raise RuntimeError(f"GET failed after {retries} tries: {url}: {last}")


def _save(name: str, content: bytes | str, day: date) -> Path:
    d = RAW / day.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(content if isinstance(content, bytes) else content.encode())
    return p


# --------------------------------------------------------------------------- #
# 1. Treasury par yield curve
# --------------------------------------------------------------------------- #
TREASURY_XML = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
_TSY_FIELDS = {  # XML element -> tenor in years
    "BC_1MONTH": 1 / 12, "BC_1_5MONTH": 1.5 / 12, "BC_2MONTH": 2 / 12, "BC_3MONTH": 0.25,
    "BC_4MONTH": 4 / 12, "BC_6MONTH": 0.5, "BC_1YEAR": 1, "BC_2YEAR": 2, "BC_3YEAR": 3,
    "BC_5YEAR": 5, "BC_7YEAR": 7, "BC_10YEAR": 10, "BC_20YEAR": 20, "BC_30YEAR": 30,
}


def treasury_par_curves(year: int) -> pd.DataFrame:
    """All daily par curves for a year. Index = date, columns = tenor (years), values = %."""
    r = _get(TREASURY_XML.format(year=year))
    _save(f"treasury_par_{year}.xml", r.content, date.today())
    root = ET.fromstring(r.content)
    rows = []
    for props in root.iter():
        if not props.tag.endswith("properties"):
            continue
        rec = {}
        for child in props:
            tag = child.tag.split("}")[-1]
            if tag == "NEW_DATE" and child.text:
                rec["date"] = datetime.fromisoformat(child.text[:10]).date()
            elif tag in _TSY_FIELDS and child.text not in (None, ""):
                rec[_TSY_FIELDS[tag]] = float(child.text)
        if "date" in rec:
            rows.append(rec)
    df = pd.DataFrame(rows).set_index("date").sort_index()
    return df[sorted(c for c in df.columns)]


def treasury_curve_on(day: date) -> tuple[date, dict[float, float]]:
    """Par curve for `day`, or the latest published date on or before it."""
    df = treasury_par_curves(day.year)
    df = df[df.index <= day]
    if df.empty:
        df = treasury_par_curves(day.year - 1)
    d = df.index[-1]
    return d, df.loc[d].dropna().to_dict()


# --------------------------------------------------------------------------- #
# 2. iShares holdings
# --------------------------------------------------------------------------- #
ISHARES_FUNDS = {
    "LQD": ("239566", "ishares-iboxx-investment-grade-corporate-bond-etf"),
    "GOVT": ("239468", "ishares-us-treasury-bond-etf"),
}
ISHARES_CSV = "https://www.ishares.com/us/products/{pid}/{slug}/latest-holdings.csv"
# Historical holdings for a past business day. Returns the same CSV layout as
# latest-holdings.csv (checked Dec 2026), so the same parser applies.
ISHARES_HIST = ("https://www.blackrock.com/varnish-api/blk-one01-product-data/product-data/api/v1/"
                "get-fund-document?appType=PRODUCT_PAGE&appSubType=ISHARES&targetSite=us-ishares"
                "&locale=en_US&portfolioId={pid}&userType=individual&asOfDate={ymd}&component=holdings")

ISHARES_COLS = {
    "Name": "name", "Sector": "sector", "Asset Class": "asset_class",
    "Market Value": "market_value", "Weight (%)": "weight_pct", "Par Value": "par",
    "CUSIP": "cusip", "Price": "price", "Duration": "ishares_duration",
    "YTM (%)": "ishares_ytm_pct", "Maturity": "maturity", "Coupon (%)": "coupon_pct",
    "Mod. Duration": "ishares_mod_duration", "Yield to Call (%)": "ishares_ytc_pct",
    "Yield to Worst (%)": "ishares_ytw_pct", "Accrual Date": "accrual",
}


def _num(x):
    if x is None:
        return None
    x = str(x).strip().replace(",", "")
    if x in ("", "-", "--", "N/A"):
        return None
    try:
        return float(x)
    except ValueError:
        return None


def parse_ishares_csv(text: str, ticker: str) -> tuple[date | None, pd.DataFrame]:
    """Parse an iShares 'latest-holdings.csv' file (header block, table, disclaimer)."""
    lines = text.lstrip("\ufeff").splitlines()
    as_of = None
    for ln in lines[:12]:
        m = re.search(r'Holdings as of,\s*"?([A-Za-z]{3} \d{1,2}, \d{4})', ln)
        if m:
            as_of = datetime.strptime(m.group(1), "%b %d, %Y").date()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("Name,"))
    body = []
    for row in csv.reader(io.StringIO("\n".join(lines[start:]))):
        if len(row) < 20:          # blank line, then the legal disclaimer
            if body:
                break
            continue
        body.append(row)
    raw = pd.DataFrame(body[1:], columns=[c.strip() for c in body[0]])
    df = raw[[c for c in ISHARES_COLS if c in raw.columns]].rename(columns=ISHARES_COLS)
    for c in ["market_value", "weight_pct", "par", "price", "ishares_duration", "ishares_ytm_pct",
              "coupon_pct", "ishares_mod_duration", "ishares_ytc_pct", "ishares_ytw_pct"]:
        if c in df:
            df[c] = df[c].map(_num)
    for c in ["maturity", "accrual"]:
        if c in df:
            df[c] = pd.to_datetime(df[c], format="%b %d, %Y", errors="coerce").dt.date
    df["fund"] = ticker
    return as_of, df


def ishares_holdings(ticker: str, local_path: str | Path | None = None,
                     as_of: date | None = None) -> tuple[date | None, pd.DataFrame]:
    """Download (or read a manually saved copy of) a fund's full holdings file.

    as_of: fetch the holdings published for a past business day instead of the latest.
    iShares sometimes blocks non-browser clients. If the download fails, open the
    fund page, click 'Download latest fund holdings CSV', and pass the file path."""
    if local_path:
        text = Path(local_path).read_text(encoding="utf-8-sig", errors="replace")
    else:
        pid, slug = ISHARES_FUNDS[ticker]
        url = (ISHARES_HIST.format(pid=pid, ymd=as_of.strftime("%Y%m%d")) if as_of
               else ISHARES_CSV.format(pid=pid, slug=slug))
        r = _get(url)
        text = r.content.decode("utf-8-sig", errors="replace")
        if not text.lstrip().startswith("iShares"):
            raise RuntimeError(f"{ticker}: iShares returned a web page, not the CSV. "
                               "Download it manually and pass local_path.")
    requested = as_of
    as_of, df = parse_ishares_csv(text, ticker)
    if requested and as_of != requested:
        raise RuntimeError(f"{ticker}: asked for holdings as of {requested}, file is as of {as_of} "
                           "(not a business day, or not published yet)")
    _save(f"ishares_{ticker}.csv", text, as_of or date.today())
    return as_of, df


ISHARES_PAGE = "https://www.ishares.com/us/products/{pid}/{slug}"
FUND_FIELDS = {  # fund-page key -> our name
    "modelOad": "effective_duration", "optionAdjustedSpread": "oas_bp",
    "fxHedgedYield": "avg_ytm_pct", "weightedAvgCouponFi": "avg_coupon_pct",
    "convexity": "convexity", "weightedAvgLife": "wam_years", "numHoldings": "n_holdings",
}


def parse_fund_characteristics(page_html: str) -> dict:
    """Fund-level analytics embedded as JSON in an iShares product page.
    Returns {our_name: {"value", "label", "as_of"}}; each field carries its own date."""
    import html as _html
    text = _html.unescape(page_html)
    out = {}
    for m in re.finditer(r'\{"name":"(\w+)"[^{}]*?"fullName":"fundamentalsAndRisk\.\w+"\}', text):
        try:
            o = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        key = FUND_FIELDS.get(o.get("name"))
        if key and key not in out and o.get("value") is not None:
            d = o.get("asOfDate")
            out[key] = {"value": float(o["value"]), "label": o.get("label"),
                        "as_of": datetime.strptime(str(d), "%Y%m%d").date().isoformat() if d else None}
    return out


def ishares_fund_characteristics(ticker: str) -> dict:
    """Latest published fund-level analytics (effective duration, OAS, ...). The page
    only shows the latest values, usually one business day behind the holdings file."""
    pid, slug = ISHARES_FUNDS[ticker]
    r = _get(ISHARES_PAGE.format(pid=pid, slug=slug))
    out = parse_fund_characteristics(r.content.decode("utf-8", errors="replace"))
    if "effective_duration" not in out or "oas_bp" not in out:
        raise RuntimeError(f"{ticker}: fund characteristics not found on the product page")
    return out


# --------------------------------------------------------------------------- #
# 3. FRED: ICE BofA OAS by rating (no API key; fredgraph CSV endpoint)
# --------------------------------------------------------------------------- #
FRED_OAS = {
    "BAMLC0A0CM": "IG all", "BAMLC0A1CAAA": "AAA", "BAMLC0A2CAA": "AA",
    "BAMLC0A3CA": "A", "BAMLC0A4CBBB": "BBB", "BAMLH0A0HYM2": "HY",
}
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
# FRED drops connections from a spoofed browser UA and from unknown custom UAs;
# the stock python-requests UA is accepted (checked Dec 2026).
FRED_UA = requests.utils.default_user_agent()


def fred_oas() -> pd.DataFrame:
    """Daily OAS (percent) for each rating index. Note: ICE limits FRED history to ~3y."""
    out = []
    for sid, label in FRED_OAS.items():
        r = _get(FRED_CSV.format(sid=sid), ua=FRED_UA)
        _save(f"fred_{sid}.csv", r.content, date.today())
        s = pd.read_csv(io.BytesIO(r.content))   # columns: observation_date, <series id>
        s.columns = ["date", label]
        s["date"] = pd.to_datetime(s["date"]).dt.date
        s[label] = pd.to_numeric(s[label], errors="coerce")
        out.append(s.set_index("date"))
    return pd.concat(out, axis=1).sort_index()


# --------------------------------------------------------------------------- #
# 4. SEC XBRL companyfacts
# --------------------------------------------------------------------------- #
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"


def sec_company_tickers() -> list[dict]:
    """SEC's ticker list: [{"cik", "ticker", "title"}], one row per ticker (a CIK can
    have several, e.g. preferred shares). Cached for 7 days under data/raw/sec/."""
    cache = RAW / "sec" / "company_tickers.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
        raw = json.loads(cache.read_text())
    else:
        r = _get(SEC_TICKERS, ua=SEC_UA)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(r.content)
        raw = r.json()
    return [{"cik": int(v["cik_str"]), "ticker": v["ticker"].upper(), "title": v["title"]}
            for v in raw.values()]


def sec_ticker_map() -> dict[str, int]:
    return {r["ticker"]: r["cik"] for r in sec_company_tickers()}


# XBRL tags by role. Issuers change tags over time (Apple stopped tagging
# InterestExpense after FY2023) and use different ones for the same concept, so
# each role has an ordered list of fallbacks. fimon/credit/fundamentals.py combines
# them (e.g. total debt = noncurrent + current) and reports "not available" rather
# than guessing when none is present for the fiscal year in question.
# Tag usage was surveyed on the top LQD issuers' latest 10-Ks (Dec 2026).
XBRL_TAGS = {
    "operating_income": ["OperatingIncomeLoss"],
    # EBIT fallback when no operating income is reported (common in pharma):
    # pre-tax income + interest expense
    "pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"],
    # cash interest paid: a different concept, used only as a labelled proxy
    "interest_paid_proxy": ["InterestPaidNet", "InterestPaid"],
    "d_and_a": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                "DepreciationAmortizationAndAccretionNet"],
    # D&A fallback: depreciation + amortization of intangibles
    "depreciation": ["Depreciation"],
    "amortization": ["AmortizationOfIntangibleAssets"],
    # Debt: an explicit total if tagged, else noncurrent + current
    "total_debt": ["DebtLongtermAndShorttermCombinedAmount"],
    "debt_noncurrent": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "debt_current_total": ["DebtCurrent"],
    "ltd_current": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "short_term_borrowings": ["ShortTermBorrowings"],
    "commercial_paper": ["CommercialPaper"],
    "other_short_term_borrowings": ["OtherShortTermBorrowings"],
    "ltd_incl_current": ["LongTermDebt"],          # used as a fallback and a cross-check
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    # anchors that define a fiscal year (any full-year 10-K period)
    "fy_anchor": ["NetIncomeLoss", "ProfitLoss", "OperatingIncomeLoss", "Revenues"],
}


def sec_company_facts(cik: int) -> dict:
    cache = RAW / "sec" / f"CIK{cik:010d}.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
        return json.loads(cache.read_text())
    time.sleep(0.12)  # SEC fair-access: <= 10 requests/second
    r = _get(SEC_FACTS.format(cik=cik), ua=SEC_UA)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(r.content)
    return r.json()
