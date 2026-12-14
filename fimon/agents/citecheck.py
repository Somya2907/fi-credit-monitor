"""Phase 3 citation check: every number in the draft cites ledger entries that contain it.

This is the graph's verifier until Phase 4 replaces it with fimon/verify (claim
extraction, direction, entity and support checks). It only checks numbers:
  - a sentence with a number must cite at least one entry, e.g. [E3] or [E3, E5]
  - every cited id must exist
  - the number must equal a value in a cited entry at the precision written
    (6.45 matches 6.4512; 1.09 matches 1.088). A sign stated in words ("fell 4bp")
    matches -4.
Ignored: ISO dates, day-month-year dates, tenor labels (10y, 3m, 2s10s), SEC form names,
citation ids, and headings.
"""
from __future__ import annotations

import re

from .ledger import EvidenceLedger

_CITE = re.compile(r"\[(E\d+(?:\s*[,;]\s*E\d+)*)\]")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DMY = re.compile(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?(?:\s+\d{4})?\b"
                  r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s+\d{4})?\b")
_SLOPE = re.compile(r"\b\d{1,2}s\d{1,2}s\b")
_TENOR = re.compile(r"(?<![\w.])\d{1,2}(?:y|yr|m|M|Y)\b")
_SEC_FORM = re.compile(r"\b(?:8-K|10-[KQ]|20-F|40-F|6-K)\b", re.IGNORECASE)
_NUM = re.compile(r"(?<![\w.])[-+−]?\$?\d[\d,]*(?:\.\d+)?")
_SENT = re.compile(r"(?<=[.!?])\s+(?=\S)")


def _numbers(obj):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _numbers(v)


def _parse(tok: str) -> tuple[float, int]:
    t = tok.replace("−", "-").replace("$", "").replace(",", "")
    decimals = len(t.split(".")[1]) if "." in t else 0
    return float(t), decimals


def _matches(x: float, decimals: int, values) -> bool:
    tol = 0.5 * 10 ** -decimals + 1e-9
    return any(abs(v - x) <= tol or abs(abs(v) - abs(x)) <= tol for v in values)


def units(text: str):
    """Sentences (and bullet lines) of the draft, skipping headings."""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        yield from (u for u in _SENT.split(s) if u.strip())


def check_citations(draft: str, ledger: EvidenceLedger) -> list[dict]:
    failures = []
    for u in units(draft):
        ids = [i.strip() for g in _CITE.findall(u) for i in re.split(r"[,;]", g)]
        body = _CITE.sub(" ", u)
        for pat in (_ISO_DATE, _DMY, _SLOPE, _TENOR, _SEC_FORM):
            body = pat.sub(" ", body)
        nums = _NUM.findall(body)
        if not nums:
            continue
        if not ids:
            failures.append({"sentence": u, "number": nums[0], "problem": "number without a citation"})
            continue
        missing = [i for i in ids if ledger.get(i) is None]
        if missing:
            failures.append({"sentence": u, "number": None, "problem": f"cites unknown evidence {missing}"})
            continue
        values = [v for i in ids for v in _numbers(ledger.get(i)["output"])]
        for tok in nums:
            x, d = _parse(tok)
            if not _matches(x, d, values):
                failures.append({"sentence": u, "number": tok,
                                 "problem": f"not found in cited evidence {ids}"})
    return failures
