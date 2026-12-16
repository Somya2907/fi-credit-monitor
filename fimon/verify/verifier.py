"""Verify extracted claims against cited ledger records and judge causal entailment."""
from __future__ import annotations

import json
import math
import logging
import re
from dataclasses import asdict, dataclass, replace
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from ..agents.ledger import CostCapExceeded, EvidenceLedger
from ..agents.llm import ModelCallFailed
from . import wording
from .claims import Claim, Extraction, Unit, citations, extract_numbers, has_causal_language, sentences

log = logging.getLogger(__name__)

_ENTITY_FIELDS = ("issuer", "ticker", "sec_title", "sector", "tenor", "asset_type", "name")
_TENOR = re.compile(r"(?<!\d)(?:\d+(?:\.\d+)?[ym]|\d+s\d+s)(?!\d)", re.IGNORECASE)
_UNITS: tuple[Unit, ...] = ("usd_mm", "usd_bn", "usd", "bp", "pct", "y", "x")
_TEXT_FIELDS = {"notes", "rules", "universe", "description"}
_SIGNED_FIELD = re.compile(r"change|pnl|signed_value|shock|shift|residual|treasury_basis|^portfolio\.|^by_sector\.|^by_asset_type\.")

_EXTRACT = """Identify claim context in a portfolio brief. The literal numeric anchors and
sentence citations were parsed by code. Return compact JSON with keys numeric, directional,
causal and unparsed.
* numeric: one object for every supplied anchor, with anchor (its ID), field (the most
specific dot-separated output field shown in its cited entry, or "" if none), entity
(the exact issuer, ticker, sector or tenor stated in the claim, or null), direction
("up", "down", "flat" or null). A direction refers to the sign of a change. Use null
for levels, even in phrases such as "rose to". A count is separate from a price or spread.
Gains and widening are up. Losses and tightening are down. A rate or Treasury rally is down
(yields fall); a sell-off is up. A move in a spread, yield or basis ("widened", "cheapened",
"tightened 13.2 bp") takes that quantity's bp change field, never a level or a P&L field:
a widening loses money, so its P&L field has the opposite sign. Omit null fields. For the two endpoints of a range such
as "4–5 bp", also give scope: every field of the cited entries the range describes (for
"from 2y through 30y", each tenor field from 2y to 30y; for "across maturities", every
maturity field), the same list on both endpoints. Give the same scope for a bound such as
"≤1 bp at every tenor" or "no more than 1 bp".
* directional: objects with sentence (its ID), field, entity, direction. Include changes
stated without a numeric magnitude or changes described by "rose to" and similar phrases.
When the subject is a group ("front-end rates", "the long end", "all sectors"), also give
scope: every field of the cited entries the group covers (the front end is each tenor up to
1y; the long end 10y and beyond).
Select a change field rather than a level field. Omit directions already captured by a
numeric anchor. For a range with two quoted endpoints, identify each endpoint's field.
* causal: sentence IDs that state a cause, attribution, driver or analytical explanation.
* unparsed: objects with sentence (its ID) and quantity (the exact words of a numeric
quantity in that sentence not covered by the supplied anchors, including numbers written
in words such as "seven" or "all three"). Exclude dates, tenor labels, names, form titles,
and directions or signs such as "unchanged", "flat" or "negative".
Copy entity names from the brief, never from the evidence. Report the actual direction
asserted in the brief. Never correct the brief or invent claim values or citations."""

_JUDGE = """Assess whether the cited evidence entails each portfolio-brief explanation.
Use only the evidence supplied for that explanation. An attribution component can support
a claim about portfolio P&L; a spread move alone cannot establish a news or issuer-level
cause. Mark unsupported any explanation that requires new facts, inference about news or
calculations not supplied by the engine. Return only JSON with key judgments, an array of
objects with id, reason (a short evidence-based sentence, written before the verdict) and
supported (boolean, consistent with the reason)."""


@dataclass(frozen=True)
class EvidenceValue:
    field: str
    value: float
    unit: Unit
    entities: tuple[str, ...]


@dataclass(frozen=True)
class Finding:
    claim: Claim
    status: Literal["verified", "mismatch", "unsupported"]
    reason: str
    scope: tuple[str, ...] = ()     # fields a group or range was checked over (kept for offline re-checks)

    def report(self) -> dict:
        out = {**asdict(self.claim), "status": self.status, "reason": self.reason}
        return out | ({"scope": list(self.scope)} if self.scope else {})

    def failure(self) -> dict:
        return {"sentence": self.claim.text, "number": self.claim.number,
                "status": self.status, "problem": self.reason}


class Judgment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int
    supported: bool
    reason: str


class Judgments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    judgments: list[Judgment]


def _field_unit(field: str, path: tuple[str, ...], changes: dict) -> Unit:
    if "changes" in path and field in changes:
        return "pct" if changes[field] == "%" else "x"
    for key in (field, *reversed(path)):
        if "_bp_by_" in key:
            return "bp"
        for unit in _UNITS:
            if key.endswith("_" + unit):
                return unit
    return "count"


def _values(output: dict) -> list[EvidenceValue]:
    values = []

    def walk(obj, path=(), entities=()):
        if isinstance(obj, dict):
            labels = tuple(str(obj[k]) for k in _ENTITY_FIELDS if obj.get(k))
            for key, value in obj.items():
                key = str(key)
                aliases = labels or entities
                if path and path[-1] in ("by_sector", "by_asset_type", "pnl_by_asset_type_usd_mm"):
                    aliases = (key,)
                if _TENOR.fullmatch(key) or re.fullmatch(r"\d+(?:\.\d+)?", key):
                    aliases = (key if not key[-1].isdigit() else key + "y",)
                elif m := re.search(r"(?:^|_)(\d+[ym])(?:_|$)", key, re.IGNORECASE):
                    aliases = (*aliases, m[1])
                walk(value, (*path, key), aliases)
        elif isinstance(obj, list):
            for item in obj:
                walk(item, path, entities)
        elif isinstance(obj, (float, int)) and not isinstance(obj, bool) and math.isfinite(obj):
            values.append(EvidenceValue(".".join(path), obj, _field_unit(path[-1], path[:-1],
                                                                        output.get("change_units", {})), entities))
        elif isinstance(obj, str) and path[-1] in _TEXT_FIELDS:
            for claim in extract_numbers(obj):
                values.append(EvidenceValue(".".join(path), claim.value, claim.unit, entities))

    walk(output)
    return values


_TENOR_WORDS = {"cmt", "par", "treasury", "treasuries", "ust", "yield", "yields", "rate", "rates",
                "note", "notes", "bond", "bonds", "tenor", "point", "the", "bucket", "buckets",
                "key", "key-rate", "krd", "maturity"}
_TENOR_KEY = re.compile(r"\d+(?:\.\d+)?[ym]")
_SLOPE = re.compile(r"\d+s\d+s")


_NUMBER_WORD = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred|thousand|"
    r"dozens?|both|half|twice|double|triple|single|several|couple|pair|handful)\b", re.IGNORECASE)
_WIDEN = re.compile(r"\b(?:widen\w*|wider|cheapen\w*|cheaper)\b", re.IGNORECASE)
_TIGHTEN = re.compile(r"\b(?:tighten\w*|tighter|richen\w*|richer)\b", re.IGNORECASE)
_GENERIC_LABELS = {"treasury", "corporate", "total", "portfolio", "govt", "lqd"}
_MOVES = {"spread", "basi", "yield"}         # singular forms: _singular("basis") is "basi"


def _singular(word: str) -> str:
    return word[:-3] + "y" if word.endswith("ies") else word[:-1] if word.endswith("s") and len(word) > 3 else word


def _entity_matches(entity: str, label: str) -> bool:
    """Same key, or every word of the label appears in the claim's entity ("corporate
    spreads" names the "corporate" asset type; "Treasuries" names "treasury")."""
    label = _entity_key(label)
    if entity == label:
        return True
    if _TENOR_KEY.fullmatch(entity) or _TENOR_KEY.fullmatch(label):
        return False
    words = {_singular(w) for w in entity.split()}
    parts = label.split()
    if len(parts) >= 3 and len(parts[-1]) <= 2:
        parts = parts[:-1]      # iShares cuts names at 34 characters: "CHARTER COMMUNICATIONS OPERATING L"
    return bool(parts) and all(_singular(w) in words for w in parts)


def _entity_key(text: str) -> str:
    text = text.casefold().strip()
    if match := re.fullmatch(r"(\d+(?:\.\d+)?)[\s-]*(y|yr|year|m|month)s?", text):
        return match[1] + match[2][0]
    # "5y CMT", "10-year Treasury yield", "the 30y": a tenor plus generic curve words
    if match := re.search(r"(?<![\w.])(\d+(?:\.\d+)?)[\s-]*(y|yr|year|m|month)s?\b", text):
        rest = (text[:match.start()] + " " + text[match.end():]).split()
        if all(word.strip(".,") in _TENOR_WORDS for word in rest):
            return match[1] + match[2][0]
    text = re.sub(r"[^\w]+", " ", text).strip()
    return re.sub(r"(?:\s+(?:inc|corp|corporation|co|company|ltd|limited|plc|mtn))+$", "", text)


def _direction(value: float) -> str:
    return "up" if value > 0 else "down" if value < 0 else "flat"


# "little changed", "broadly unchanged": a flat claim that allows small moves. Plain
# "unchanged" / "flat" stays exact (at the tool's rounding).
_NEAR_FLAT = re.compile(r"\b(?:little|barely|hardly)\s+(?:changed|moved)\b|\bbarely\s+budged\b|"
                        r"\b(?:broadly|roughly|largely|essentially|nearly|mostly|about)\s+(?:unchanged|flat|steady)\b",
                        re.IGNORECASE)
NEAR_FLAT_BP = 1.0
_FLAT_TO_SLIGHTLY = re.compile(r"\b(?:unchanged|flat)\s+to\s+slightly\s+(higher|up|wider|firmer|lower|down|tighter|softer)\b",
                               re.IGNORECASE)


def _moves(item: EvidenceValue, direction: str, near_flat: bool) -> bool:
    if direction == "flat" and near_flat and item.unit == "bp":
        return abs(item.value) <= NEAR_FLAT_BP + 1e-9
    return _direction(item.value) == direction


def _near_flat(claim: Claim) -> bool:
    """A hedged flat word in the claim's own clause: the clause naming the group or the
    entity, or the whole sentence if it has one clause. "Yields barely moved; ... other tenors
    were unchanged": the hedge does not reach the strict "unchanged"."""
    own, _ = _group_clause(claim)
    if own is not None:
        return bool(_NEAR_FLAT.search(own))
    clauses = [c for c in re.split(r"[;,]|\bwhile\b|\bwhereas\b|\bbut\b", claim.text) if c.strip()]
    hedged = [c for c in clauses if _NEAR_FLAT.search(c)]
    if not hedged:
        return False
    entity = (claim.entity or "").casefold().strip()
    if not entity:
        # No subject to place the claim: the hedge counts only if no clause also states a
        # plain "unchanged" or "flat", which the claim might be (then it stays exact).
        plain = re.compile(r"\b(?:unchanged|flat)\b(?!\s+to\b)", re.IGNORECASE)
        return not any(plain.search(_NEAR_FLAT.sub("", c)) for c in clauses)
    return len(clauses) == 1 or any(entity in c.casefold() for c in hedged)


def _local_subject(claim: Claim) -> str:
    """The last words before the number since the previous number ("..., as Treasury gains ("):
    the record the sentence itself attaches to it."""
    tail = re.split(r"\d", claim.before)[-1]
    return _entity_key(" ".join(re.findall(r"[A-Za-z&]+", tail)[-3:]))


def _matches(claim: Claim, evidence: EvidenceValue) -> bool:
    number = (claim.number or "").replace(",", "")
    decimal = re.search(r"\.(\d+)", number)
    rounding = 0.5 * 10 ** -len(decimal[1] if decimal else "") if number else 0
    tolerance = {"bp": 0.5, "y": 0.01, "count": 0}.get(evidence.unit, abs(evidence.value) * 0.01)
    quoted = claim.value
    if claim.direction and not number.lstrip("$").startswith(("-", "−", "+")) and quoted >= 0:
        quoted = -quoted if claim.direction == "down" else quoted
    if quoted and _direction(quoted) != _direction(evidence.value):
        return False
    return abs(quoted - evidence.value) <= max(rounding, tolerance) + 1e-9


def verify_claim(claim: Claim, evidence: dict[str, list[EvidenceValue]],
                 entailment: tuple[bool, str] | None = None) -> Finding:
    if not claim.cited_evidence:
        return Finding(claim, "unsupported", "Claim has no evidence citation")
    if missing := [eid for eid in claim.cited_evidence if eid not in evidence]:
        return Finding(claim, "unsupported", f"Unknown evidence citation {', '.join(missing)}")
    if claim.kind == "causal":
        if not entailment:
            return Finding(claim, "unsupported", "Causal claim requires an entailment judgment")
        supported, reason = entailment
        return Finding(claim, "verified" if supported else "unsupported", reason)
    cited = [item for eid in claim.cited_evidence for item in evidence[eid]]
    # The extracted field is a hint. If it names no field of the cited entries (empty, or a
    # field from another entry's layout), check the claim against every value of the cited
    # entries instead: unit, entity, direction and value must still match.
    named = [item for item in cited if claim.field and item.field.casefold() == claim.field.casefold()]
    if claim.kind == "direction" and not any(_SIGNED_FIELD.search(item.field) for item in named):
        named = []              # a direction is checked against change fields, never a level
    if claim.kind == "direction" and named and all(item.unit == "bp" for item in named):
        moves = {(kind, direction) for _, kind, direction in wording.move_phrases(claim.text)}
        if len({d for _, d in moves}) == 1 and {_singular(w) for w in _entity_key(claim.entity or "").split()} & (
                _MOVES | {"cash", "price"}):
            claim = replace(claim, direction=next(iter(moves))[1])   # "cash prices richened" is down
    if claim.kind == "direction" and named and all(item.unit.startswith("usd") for item in named):
        # "Spreads widened" paired with spread P&L (negative when spreads widen): check the
        # move on that quantity's own bp change fields; every one must agree.
        words = {_singular(w) for w in _entity_key(claim.entity or "").split()} & _MOVES
        own = [item for item in cited if item.unit == "bp" and _SIGNED_FIELD.search(item.field)
               and words & {_singular(w) for w in re.split(r"[._]", item.field.casefold())}]
        # A credit spread move is the change net of the Treasury basis; the raw change vs
        # the CMT curve is not a credit move (CLAUDE.md), so it does not vote.
        own = [item for item in own if "net" in item.field] or own
        # The sentence's own move word decides when it is unambiguous ("cheapening" is up even
        # if the extractor said "down" for the loss). Otherwise "down" may describe the P&L or
        # the move, and either consistent reading is accepted.
        widen, tighten = bool(_WIDEN.search(claim.text)), bool(_TIGHTEN.search(claim.text))
        word = "up" if widen and not tighten else "down" if tighten and not widen else None
        pnl_agrees = all(_direction(item.value) == claim.direction for item in named)
        if own and (word or not pnl_agrees):
            agree = all(_direction(item.value) == (word or claim.direction) for item in own)
            return Finding(claim, "verified" if agree else "mismatch",
                           f"All {len(own)} bp change fields of the quantity agree" if agree
                           else "The claimed direction disagrees with the signed evidence")
    if not named:
        finding = _check(claim, cited, cited, hinted=False)
        if finding.status != "verified" and claim.field and not any(
                item.field.casefold() == claim.field.casefold() for item in cited):
            # Usually a wrong citation: say so, so a revision can fix the citation.
            finding = replace(finding, reason=f"{finding.reason}; the cited entries "
                              f"({', '.join(claim.cited_evidence)}) have no field {claim.field}")
        return finding
    finding = _check(claim, named, cited, hinted=True)
    retry = None
    if finding.reason.startswith(_HINT_MISSES[:2]):
        # The hint chose the wrong list for this entity (an issuer under "widest" that is in
        # "tightest"), or a field in another unit: check every cited value, as with no hint.
        retry = _check(claim, cited, cited, hinted=False)
    elif finding.reason.startswith(_HINT_MISSES[2]):
        # The hinted field holds another value. Look only in the sentence's other cited entries
        # ("net rates gain of +$1.35mm [E1, E11]" hinted at E1's total, the number is E11's): a
        # wrong value for the hinted record itself ("the 30y fell 5 bp") must not be rescued by
        # another field of the same entry.
        hinted = {id(item) for item in named}
        others = [item for eid in claim.cited_evidence if not any(id(i) in hinted for i in evidence[eid])
                  for item in evidence[eid]]
        retry = _check(claim, others, cited, hinted=False) if others else None
    if retry is not None:
        if retry.status == "verified":
            return retry
    return finding


_HINT_MISSES = ("The cited record does not match", "The cited output has no matching field and unit",
                "The claimed value is outside the tolerance")

# ---- rule thresholds quoted from a rule text ("hits the debt/EBITDA > 4x rule")
_COMPARATOR = re.compile(r"(?:[<>≤≥]=?|\b(?:more|less|greater|fewer)\s+than|\babove|\bbelow|\bover|\bunder|"
                         r"\bexceed\w*)\s*[$+−-]?\s*$", re.IGNORECASE)


def _threshold(claim: Claim, evidence: dict[str, list[EvidenceValue]]) -> Finding | None:
    """A number after a comparator that a cited rule text states ('debt/EBITDA > 4x' in the
    watchlist's rules) is the rule's threshold, not a measured value of the record."""
    if claim.value is None or not _COMPARATOR.search(claim.before) or not claim.cited_evidence:
        return None
    texts = [item for eid in claim.cited_evidence for item in evidence.get(eid, [])
             if item.field.rsplit(".", 1)[-1] in _TEXT_FIELDS and item.unit == claim.unit]
    if any(abs(item.value - claim.value) < 1e-9 for item in texts):
        return Finding(replace(claim, field=next(i.field for i in texts if abs(i.value - claim.value) < 1e-9)),
                       "verified", "A threshold quoted from the cited rule text")
    return None


# ---- curve segments named in the text ("the belly-to-long-end", "the front end")
_SEGMENT_STOP = {"and", "to", "the", "of"}


def _segments(outputs: dict[str, dict]) -> dict[str, list[str]]:
    """Curve segments of cited curve outputs, with the tenor fields each covers."""
    out = {}
    for output in outputs.values():
        for seg, r in (output.get("change_range_bp") or {}).items():
            if isinstance(r, dict) and r.get("covers"):
                out[seg] = [f"tenor_change_bp.{t}" for t in str(r["covers"]).split()]
    return out


def _segment_scope(claim: Claim, segments: dict[str, list[str]]) -> list[str] | None:
    """The fields of the one segment the claim names: by its entity, or else by the clause
    that holds its number. None when no single segment is named."""
    def named(text: str) -> list[str]:
        words = {_singular(w) for w in re.findall(r"[a-z]+", text.casefold())}
        return [seg for seg in segments
                if all(_singular(w) in words for w in seg.split("_") if w not in _SEGMENT_STOP)]
    if claim.entity and len(hits := named(claim.entity)) == 1:
        return segments[hits[0]]
    # the number as a token: "3" must not match the citation "[E3]" of another clause
    token = re.compile(rf"(?<![\w.]){re.escape(claim.number)}(?![\w.])") if claim.number else None
    clauses = [c for c in re.split(r";|\bwhile\b|\bwhereas\b|\bbut\b", claim.text)
               if token.search(c)] if token else []
    if claim.kind == "direction":
        own, _ = _group_clause(claim)
        clauses = [own] if own else []
    found = {seg for c in clauses for seg in named(c)}
    return segments[found.pop()] if len(found) == 1 else None


def _range_span(low: Claim, high: Claim) -> tuple[float, float] | None:
    """Tenors named in the range's own clause: '4–5 bp from 2y through 30y'."""
    lo = re.sub(r"[^\d.]", "", low.number or "")
    hi = re.sub(r"[^\d.]", "", high.number or "")
    text = low.text
    for part in re.split(r";|\bwhile\b|\bwhereas\b", text.replace("−", "-")):
        m = lo and hi and re.search(rf"(?<![\d.]){re.escape(lo)}\s*\S*\s*(?:[–-]|to)\s*\$?{re.escape(hi)}(?![\d.])",
                                    part)
        if m:
            return wording.tenor_span(part, near=(m.start(), m.end()))
    return None


def verify_range(low: Claim, high: Claim, scope: list[str],
                 evidence: dict[str, list[EvidenceValue]], bound: bool = False) -> list[Finding] | None:
    """A range ("fell 4–5 bp from 2y through 30y") holds only if every value in its scope lies
    inside it and its endpoints are the smallest and largest of them. None when the scope
    names fewer than two cited values: the endpoints are then checked one by one."""
    if not low.cited_evidence or any(eid not in evidence for eid in low.cited_evidence):
        return None
    fields = {f.casefold() for f in (scope or (low.field or "", high.field or "")) if f}
    cited = [item for eid in low.cited_evidence for item in evidence[eid] if not low.unit or item.unit == low.unit]
    if span := _range_span(low, high):
        # The text names the tenors ("from 2y through 30y"): code sets the scope, not the extractor.
        families = {f.rsplit(".", 1)[0] for f in fields if "." in f}
        in_span = [item for item in cited
                   if (not families or item.field.casefold().rsplit(".", 1)[0] in families)
                   and (y := wording.tenor_years(item.field.rsplit(".", 1)[-1])) is not None
                   and span[0] - 1e-9 <= y <= span[1] + 1e-9]
        if len(in_span) >= (1 if bound else 2):
            fields = {item.field.casefold() for item in in_span}
    values = [item for item in cited if item.field.casefold() in fields]
    if len(values) < (1 if bound else 2):
        return None
    numbers = [(c.number or "").replace(",", "").lstrip("$") for c in (low, high)]
    lo, hi = low.value, high.value
    direction = low.direction or high.direction
    observed = [item.value for item in values]
    if bound:
        observed, direction = [abs(v) for v in observed], None     # "≤1 bp": a bound on the size
    elif not any(n.startswith(("-", "−", "+")) for n in numbers):
        if direction == "down":
            lo, hi = -hi, -lo
        elif direction is None:
            observed = [abs(v) for v in observed]       # "moved 4–5 bp": magnitudes only
    lo, hi = sorted((lo, hi))
    decimals = max(len(m[1]) if (m := re.search(r"\.(\d+)", n)) else 0 for n in numbers)
    unit_tol = {"bp": 0.5, "y": 0.01, "count": 0}.get(values[0].unit, max(abs(lo), abs(hi)) * 0.01)
    tol = max(unit_tol, 0.5 * 10 ** -decimals) + 1e-9
    label = f"range over {len(values)} fields"
    outside = [(item, v) for item, v in zip(values, observed) if not lo - tol <= v <= hi + tol]
    if outside:
        item, v = outside[0]
        status, reason = "mismatch", f"{item.field} = {item.value} is outside the claimed range"
    elif not bound and (abs(min(observed) - lo) > tol or abs(max(observed) - hi) > tol):
        status, reason = "mismatch", ("The range endpoints are not the smallest and largest values in its scope "
                                      f"({min(observed)} to {max(observed)})")
    else:
        status, reason = "verified", f"All {len(values)} values in the range's scope lie within it"
    return [Finding(replace(c, field=label), status, reason) for c in (low, high)]


def _group_clause(claim: Claim) -> tuple[str | None, list[str]]:
    """(the clause that names the group, the sentence's other clauses). None when no single
    clause names the group's words ("front end", "belly and long end", "yields")."""
    clauses = [c for c in re.split(r";|\bwhile\b|\bwhereas\b|\bbut\b", claim.text) if c.strip()]
    words = [w for w in re.findall(r"[a-z]+", (claim.entity or "").casefold()) if len(w) > 3 and w not in _TENOR_WORDS]
    named = [c for c in clauses if words and all(w in c.casefold() for w in words)]
    if len(named) == 1:
        return named[0], [c for c in clauses if c is not named[0]]
    return None, clauses


def _group_spans(claim: Claim, scope: list[str]) -> tuple[tuple[float, float] | None, list[tuple[float, float]]]:
    """(the tenor span of the group, spans the sentence gives to other clauses).

    The group's span is in the clause that names the group ('belly and long end ... (2y through
    30y); the front end ... (1M through 1y)'). A span in another clause is not the group's, and
    its tenors are not in the group: "rallied from 2y through 30y; front-end tenors were little
    changed" names no span for the front end. When no clause names the group (the extractor gave
    no entity), the sentence's only span is the group's unless the sentence has several clauses
    and the span holds less than half the extracted scope: then it belongs to another clause."""
    own, others = _group_clause(claim)
    spans = [sp for c in others if (sp := wording.tenor_span(c))]
    if own is not None:
        return wording.tenor_span(own), spans
    if len(spans) != 1:
        return None, []
    span = spans[0]
    years = [y for f in scope if (y := wording.tenor_years(f.rsplit(".", 1)[-1])) is not None]
    inside = sum(span[0] - 1e-9 <= y <= span[1] + 1e-9 for y in years)
    if len(others) > 1 and years and 2 * inside < len(years):
        return None, [span]
    return span, []


def verify_group(claim: Claim, scope: list[str], evidence: dict[str, list[EvidenceValue]]) -> Finding | None:
    """A direction stated for a group ("front-end rates were unchanged") must hold for every
    field the group covers. None when the scope names fewer than two cited signed values."""
    if not claim.cited_evidence or any(eid not in evidence for eid in claim.cited_evidence):
        return None
    fields = {f.casefold() for f in scope}
    values = [item for eid in claim.cited_evidence for item in evidence[eid]
              if item.field.casefold() in fields and _SIGNED_FIELD.search(item.field)]
    span, excluded = _group_spans(claim, scope)
    if span:
        # The text names the group's tenors ("fell 3–5 bp from 2y through 30y"): code sets the
        # scope, from every cited field of the same kind inside the span.
        families = {f.rsplit(".", 1)[0] for f in fields if "." in f}
        in_span = [item for eid in claim.cited_evidence for item in evidence[eid]
                   if _SIGNED_FIELD.search(item.field) and item.field.casefold().rsplit(".", 1)[0] in families
                   and (y := wording.tenor_years(item.field.rsplit(".", 1)[-1])) is not None
                   and span[0] - 1e-9 <= y <= span[1] + 1e-9]
        if len(in_span) >= 2:
            values = in_span
    elif excluded:
        inside = lambda y: any(lo - 1e-9 <= y <= hi + 1e-9 for lo, hi in excluded)
        values = [item for item in values if (y := wording.tenor_years(item.field.rsplit(".", 1)[-1])) is None
                  or not inside(y)]
    if len(values) < 2:
        return None
    claim = replace(claim, field=f"group of {len(values)} fields")
    own, _ = _group_clause(claim)
    far = wording.flat_to(claim.text) if claim.direction == "flat" else None
    phrase = f"unchanged to {far:+g} bp" if far is not None else ""
    if claim.direction == "flat" and far is None and (m := _FLAT_TO_SLIGHTLY.search(own or claim.text)):
        # "flat to slightly higher": a one-sided range from zero, up to the near-flat limit
        far = NEAR_FLAT_BP if m[1].casefold() in ("higher", "up", "wider", "firmer") else -NEAR_FLAT_BP
        phrase = f"{m[0]}, i.e. 0 to {far:+g} bp"
    if far is not None:
        # "unchanged to +1 bp": a range from zero, not a flat claim
        lo, hi = sorted((0.0, far))
        outside = [item for item in values if not lo - 0.5 <= item.value <= hi + 0.5]
        if outside:
            return Finding(claim, "mismatch", f"{outside[0].field} = {outside[0].value} is outside '{phrase}'")
        return Finding(claim, "verified", f"All {len(values)} fields lie between 0 and {far:+g} bp")
    near = _near_flat(claim)
    for item in values:
        if not _moves(item, claim.direction, near):
            return Finding(claim, "mismatch", f"{item.field} = {item.value} does not move {claim.direction}"
                                              + (f" (within {NEAR_FLAT_BP:g} bp)" if near and claim.direction == "flat" else ""))
    what = f"stay within {NEAR_FLAT_BP:g} bp" if near and claim.direction == "flat" else f"move {claim.direction}"
    return Finding(claim, "verified", f"All {len(values)} fields of the group {what}")


def _identities(item: EvidenceValue) -> list[str]:
    """Labels that name a record (issuer, ticker, sector, asset type); tenor aliases are not."""
    return [label for label in item.entities if not _TENOR_KEY.fullmatch(_entity_key(label))]


def _same_name(entity: str, label: str) -> bool:
    norm = lambda text: " ".join(_singular(word) for word in _entity_key(text).split())
    return norm(entity) == norm(label)


def _check(claim: Claim, candidates: list[EvidenceValue], cited: list[EvidenceValue], *, hinted: bool) -> Finding:
    if claim.unit:
        candidates = [item for item in candidates if item.unit == claim.unit]
    if not candidates:
        return Finding(claim, "mismatch", "The cited output has no matching field and unit")
    if claim.entity and claim.entity.startswith("≈"):
        # "1.4 bp (≈1y)": the bucket nearest the stated tenor, within 20% (at least 0.5y)
        want = wording.tenor_years(claim.entity)
        years = {id(item): y for item in candidates for label in item.entities
                 if (y := wording.tenor_years(label)) is not None}
        close = [item for item in candidates if id(item) in years
                 and abs(years[id(item)] - want) <= max(0.5, 0.2 * want)]
        if not close:
            return Finding(claim, "mismatch", f"No cited maturity bucket is close to {claim.entity}")
        nearest = min(abs(years[id(item)] - want) for item in close)
        candidates = [item for item in close if abs(years[id(item)] - want) == nearest]
    elif claim.entity:
        entity = _entity_key(claim.entity)
        if all(word in _TENOR_WORDS for word in entity.split()):
            matched = candidates    # "CMT", "Treasury yields": the curve itself, not a record
        elif _TENOR_KEY.fullmatch(entity):
            matched = [item for item in candidates if any(_entity_key(label) == entity for label in item.entities)]
        elif hinted and all(_entity_key(label) in _GENERIC_LABELS for item in candidates
                            for label in _identities(item)):
            # A descriptive subject ("the portfolio", "the risk-off scenario", "Corporate weight")
            # of an aggregate or asset-type field. An asset type that names a labeled value must
            # match it; issuer and sector records stay strict (the branch below).
            labeled = [item for item in candidates if any(_entity_matches(entity, l) for l in _identities(item))]
            generic = any(_same_name(entity, g) or _entity_matches(entity, g) for g in _GENERIC_LABELS)
            if not labeled and generic and (local := _local_subject(claim)):
                # The extractor gave the aggregate ("Portfolio") but the words at the number name
                # an asset type ("as Treasury gains (+$17.58mm)"): the sentence's own words decide.
                labeled = [item for item in candidates if any(_entity_matches(local, l) for l in _identities(item))]
            matched = labeled or ([item for item in candidates if not _identities(item)] if generic else candidates)
        else:
            matched = [item for item in candidates
                       if any(_entity_matches(entity, label) for label in _identities(item))]
            if not matched and not any(_same_name(entity, label) for item in cited for label in _identities(item)):
                # Not a record of the cited entries: a descriptive subject, checked against
                # values that belong to no record. A named record must match its own values.
                matched = [item for item in candidates if not _identities(item)]
        if not matched:
            return Finding(claim, "mismatch", f"The cited record does not match {claim.entity}")
        candidates = matched
    if claim.direction and claim.kind != "direction" and not any(_SIGNED_FIELD.search(i.field) for i in candidates):
        # A direction attached to a level ("4.48x, down from 4.94x") is not checkable on
        # the level itself; both levels are still checked as values.
        claim = replace(claim, direction=None)
    if claim.direction:
        near = _near_flat(claim)
        candidates = [item for item in candidates
                      if _SIGNED_FIELD.search(item.field) and _moves(item, claim.direction, near)]
        if not candidates:
            return Finding(claim, "mismatch", "The claimed direction disagrees with the signed evidence")
    if claim.value is not None and not any(_matches(claim, item) for item in candidates):
        return Finding(claim, "mismatch", "The claimed value is outside the tolerance of the cited field")
    return Finding(claim, "verified", "The cited field supports the claim")


def _brief_error(error: Exception) -> str:
    """First line of a validation error, so a blocked run says what the model got wrong."""
    lines = [line.strip() for line in str(error).splitlines() if line.strip() and "errors.pydantic.dev" not in line]
    return " ".join(lines[:3])[:200]


def _request(invoke, stage: str, instructions: str, payload, schema):
    response = invoke(stage, [SystemMessage(instructions),
                              HumanMessage(json.dumps(payload, separators=(",", ":")))])
    text = str(response.text).strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    if text.startswith("[") and len(schema.model_fields) == 1:
        # A bare list for a one-list schema ([{...}, {...}] for {"judgments": [...]}): slicing
        # from the first { to the last } would leave "{...}, {...}", which is not JSON.
        text = text[:text.rindex("]") + 1] if "]" in text else text
        return schema.model_validate({next(iter(schema.model_fields)): json.loads(text)})
    if not text.startswith("{") and "{" in text:
        text = text[text.index("{"):text.rindex("}") + 1]     # prose around the JSON object
    return schema.model_validate_json(text)


def _level_records(output) -> list[tuple[dict, str, str, str]]:
    """Dicts holding a bp change with the day-0 and day-1 levels it is reported against:
    (record, change key, day-0 key, day-1 key), e.g. a spread mover's change_bp and z_spread_day0/1_bp."""
    found = []
    if isinstance(output, dict):
        for k0 in [k for k in output if re.fullmatch(r"(\w*?)day0_bp", str(k))]:
            stem = k0[:-len("day0_bp")]
            k1 = stem + "day1_bp"
            kc = next((k for k in (stem + "change_bp", "change_bp") if k in output), None)
            if kc and k1 in output and all(isinstance(output[k], (int, float)) for k in (k0, k1, kc)):
                found.append((output, kc, k0, k1))
        for value in output.values():
            found.extend(_level_records(value))
    elif isinstance(output, list):
        for item in output:
            found.extend(_level_records(item))
    return found


def _mixed_basis(line: str, outputs: list[dict]) -> list[Finding]:
    """'tightened 13.2 bp to 372.9 bp' must equal the move between the cited levels."""
    out = []
    records = [r for o in outputs for r in _level_records(o)]
    for c in wording.change_to_level(line):
        tol_change = 0.5 * 10 ** -c["change_dp"] + 1e-9
        tol_end = 0.5 * 10 ** -c["end_dp"] + 1e-9
        for record, kc, k0, k1 in records:
            if abs(abs(record[kc]) - abs(c["change"])) > tol_change or abs(record[k1] - c["end"]) > tol_end:
                continue
            raw = record[k1] - record[k0]
            claim = Claim(line, entity=c["phrase"], cited_evidence=citations(line), field=kc, kind="numeric")
            if abs(raw - c["change"]) > tol_change + 0.1:     # day-0/day-1 levels are rounded to 0.1 bp
                out.append(Finding(claim, "mismatch",
                                   f"'{c['phrase']}' joins {kc} = {record[kc]} to the level {k1} = {record[k1]}, "
                                   f"but the levels moved {record[k0]} -> {record[k1]} = {raw:+.1f} bp: "
                                   f"the change and the level are on different bases"))
            break
    return out


def _named(label: str, clause: str) -> bool:
    label = label.strip()
    if _TENOR.fullmatch(label) or re.fullmatch(r"\d+(?:\.\d+)?y", label):
        return re.search(rf"(?<![\w.]){re.escape(label)}\b", clause, re.IGNORECASE) is not None
    return len(label) > 2 and label.casefold() in clause.casefold()


def _superlatives(line: str, cited: list[EvidenceValue]) -> list[Finding]:
    """'most stressed' is unsupported; 'largest tightener' must hold the extreme cited value."""
    out = []
    for phrase in wording.evaluative_superlatives(line):
        claim = Claim(line, entity=phrase, cited_evidence=citations(line), kind="direction")
        out.append(Finding(claim, "unsupported", f"'{phrase}' ranks on a judgement no cited output measures: "
                                                 f"name the metric instead (e.g. highest debt/EBITDA)"))
    for sup in wording.ranked_superlatives(line):
        values = [v for v in cited if v.entities and re.search(sup["field"], v.field)]
        if not values:
            continue
        best = {}
        for v in values:                       # one value per entity: its most extreme
            key = v.entities[0]
            if key not in best or (v.value > best[key] if sup["extreme"] == "max" else v.value < best[key]):
                best[key] = v.value
        named = {e for e in best if any(_named(alias, sup["clause"]) for v in values if v.entities[0] == e
                                        for alias in v.entities)}
        if not named:
            continue
        ranked = sorted(best, key=best.get, reverse=sup["extreme"] == "max")
        top = ranked[:len(named)]
        cutoff = best[top[-1]]
        ok = all((best[e] >= cutoff) if sup["extreme"] == "max" else (best[e] <= cutoff) for e in named)
        claim = Claim(line, entity=sup["phrase"], cited_evidence=citations(line), field=sup["field"], kind="numeric")
        if ok:
            out.append(Finding(claim, "verified", f"'{sup['phrase']}': {', '.join(sorted(named))} "
                                                  f"{'is' if len(named) == 1 else 'are'} the top {len(named)} "
                                                  f"of {len(best)} cited"))
        else:
            leaders = ", ".join(f"{e} ({best[e]:g})" for e in top)
            out.append(Finding(claim, "mismatch", f"'{sup['phrase']}' names {', '.join(sorted(named))}, but the "
                                                  f"{'largest' if sup['extreme'] == 'max' else 'smallest'} cited "
                                                  f"values are {leaders}"))
    return out


def _wording_findings(lines: list[str], evidence: dict[str, list[EvidenceValue]],
                      outputs: dict[str, dict] | None = None) -> list[Finding]:
    """Level comparisons ("fell to A from B"), spread or basis moves stated in words, and
    changes joined to levels on a different basis ("tightened 13.2 bp to 372.9 bp")."""
    out = []
    for line in lines:
        cited = [item for eid in citations(line) if eid in evidence for item in evidence[eid]]
        if outputs:
            out.extend(_mixed_basis(line, [outputs[eid] for eid in citations(line) if eid in outputs]))
        out.extend(_superlatives(line, cited))
        for problem in wording.level_conflicts(line):
            out.append(Finding(Claim(line, cited_evidence=citations(line), kind="direction"), "mismatch", problem))
        for phrase, kind, direction in wording.move_phrases(line):
            if kind == "spread":
                fields = [i for i in cited if i.unit == "bp" and "corp_spread_change" in i.field]
                fields = [i for i in fields if "net" in i.field] or fields
            else:
                fields = [i for i in cited if i.unit == "bp" and "treasury_basis_bp" in i.field]
            if not fields:
                continue        # the cited entries do not measure this move; the extractor's claims cover it
            claim = Claim(line, entity=phrase, direction=direction, cited_evidence=citations(line),
                          field=f"{kind} change ({len(fields)} fields)", kind="direction")
            wrong = [i for i in fields if _direction(i.value) != direction]
            out.append(Finding(claim, "mismatch", f"'{phrase}' is {direction}, but {wrong[0].field} = {wrong[0].value}")
                       if wrong else Finding(claim, "verified", f"'{phrase}' agrees with {len(fields)} cited fields"))
    return out


def _covered(quantity: str, line: str, anchored: set[float]) -> bool:
    """Drop an 'unparsed' report whose quoted digits are all anchors of that sentence (or a
    tenor or slope label). A quote not in the sentence, or a quantity in words, stays flagged."""
    if quantity.casefold() not in line.casefold():
        return False
    if not re.search(r"\d", quantity) and not _NUMBER_WORD.search(quantity):
        return True     # "negative", "not available", "most stressed": no quantity to anchor
    text = _SLOPE.sub(" ", quantity)
    text = re.sub(r"(?<![\w.])\d+[\s-]*(?:y|yr|year|m|month)s?\b", " ", text, flags=re.IGNORECASE)
    numbers = re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", text)     # not DV01, CS01, E7
    if not numbers:
        return bool(re.search(r"\d", quantity))     # only tenor or slope labels; words stay flagged
    return all(any(abs(float(n.replace(",", "")) - abs(v)) < 1e-9 for v in anchored) for n in numbers)


def _drop_unknown_ids(extraction: Extraction, lines: list[str], n_anchors: int) -> Extraction:
    """Items that point at a sentence or anchor that doesn't exist are dropped one by one, not
    the whole extraction (a live run lost all three drafts' extractions to one bad id each).
    Every number is still checked through its own anchor, which fails closed without a reading;
    causal sentences are also found from their wording. A misplaced quote moves to the sentence
    that contains it. Dropped items are logged."""
    ok = lambda i: isinstance(i, int) and 0 <= i < len(lines)
    dropped = [f"numeric anchor {c.anchor}" for c in extraction.numeric if not 0 <= c.anchor < n_anchors]
    dropped += [f"directional sentence {c.sentence}" for c in extraction.directional if not ok(c.sentence)]
    dropped += [f"causal sentence {i}" for i in extraction.causal if not ok(i)]
    unparsed = []
    for u in extraction.unparsed:
        idx = u if isinstance(u, int) else u.sentence
        if ok(idx):
            unparsed.append(u)
        elif not isinstance(u, int) and (home := next((i for i, line in enumerate(lines)
                                                       if u.quantity.casefold() in line.casefold()), None)) is not None:
            unparsed.append(u.model_copy(update={"sentence": home}))
        else:
            dropped.append(f"unparsed sentence {idx}")
    if dropped:
        log.warning("claim extraction: dropped %d item(s) with unknown ids (%d sentences, %d anchors): %s",
                    len(dropped), len(lines), n_anchors, ", ".join(dropped[:10]))
    return extraction.model_copy(update={
        "numeric": [c for c in extraction.numeric if 0 <= c.anchor < n_anchors],
        "directional": [c for c in extraction.directional if ok(c.sentence)],
        "causal": [i for i in extraction.causal if ok(i)],
        "unparsed": unparsed})


def verify_draft(draft: str, ledger: EvidenceLedger, invoke) -> tuple[list[Finding], str | None]:
    """Extract claim context once and judge all supported-by-citation causes in one call."""
    lines = sentences(draft)
    if not lines:
        return [Finding(Claim(draft), "unsupported", "The writer returned an empty draft")], None

    evidence = {entry["id"]: _values(entry["output"]) for entry in ledger.entries}
    anchors = [(idx, claim) for idx, line in enumerate(lines) for claim in extract_numbers(line)]
    payload = {"sentences": dict(enumerate(lines)),
               "anchors": [{"anchor": idx, "sentence": line, "number": claim.number, "unit": claim.unit}
                           for idx, (line, claim) in enumerate(anchors)],
               "fields": {eid: sorted({item.field for item in evidence[eid]})
                          for eid in dict.fromkeys(eid for line in lines for eid in citations(line))
                          if eid in evidence}}
    try:
        extraction = _request(invoke, "claim_extraction", _EXTRACT, payload, Extraction)
        extraction = _drop_unknown_ids(extraction, lines, len(anchors))
        contexts = {}
        for context in extraction.numeric:
            contexts.setdefault(context.anchor, context)
    except CostCapExceeded as error:
        return [Finding(Claim(draft), "unsupported", "Cost cap stopped claim extraction")], str(error)
    except ModelCallFailed as error:
        return [Finding(Claim(draft), "unsupported", str(error))], str(error)
    except ValueError as error:
        return [Finding(Claim(draft), "unsupported",
                        f"Invalid or incomplete structured claim extraction ({_brief_error(error)})")], None

    outputs = {e["id"]: e["output"] for e in ledger.entries}
    cited_segments = lambda c: _segments({eid: outputs[eid] for eid in c.cited_evidence if eid in outputs})
    findings, done = [], set()
    for idx, (line, claim) in enumerate(anchors):
        if idx in done:
            continue
        if idx not in contexts:     # the extractor skipped it: this anchor alone fails closed
            findings.append(Finding(claim, "unsupported", "The claim extraction gave this number no interpretation"))
            continue
        context = contexts[idx]
        claim = replace(claim, field=context.field, entity=context.entity, direction=context.direction)
        if threshold := _threshold(claim, evidence):
            findings.append(threshold)
            continue
        segment = _segment_scope(claim, cited_segments(claim))
        if segment:
            context = context.model_copy(update={"scope": segment})   # the curve tool's own tenors
        # What the text says next to the number outranks the extractor's reading.
        if tenor := wording.bound_tenor(claim.before, claim.after):
            claim = replace(claim, entity=tenor)
        if verb := wording.verb_direction(claim.before, claim.unit):
            if wording.sign_conflict(claim.number or "", verb[1]):
                findings.append(Finding(claim, "mismatch", f"The sign of {claim.number} contradicts '{verb[0]}'"))
                if claim.range_part == "low":
                    done.add(idx + 1)
                continue
            claim = replace(claim, direction=verb[1])
        if claim.range_part == "max":
            bounded = verify_range(replace(claim, value=0.0, number="0"), claim, context.scope, evidence,
                                   bound=True)
            if bounded:
                findings.extend(replace(f, scope=tuple(context.scope)) for f in bounded[1:])
                continue
        if (claim.range_part == "low" and idx + 1 < len(anchors) and anchors[idx + 1][0] == line
                and idx + 1 in contexts):
            other = contexts[idx + 1]
            high = replace(anchors[idx + 1][1], field=other.field, entity=other.entity,
                           direction=claim.direction if verb else other.direction or claim.direction)
            range_scope = segment or [*context.scope, *other.scope]
            ranged = verify_range(claim, high, range_scope, evidence)
            if ranged:
                findings.extend(replace(f, scope=tuple(dict.fromkeys(range_scope))) for f in ranged)
                done.add(idx + 1)
                continue
        findings.append(verify_claim(claim, evidence))
    anchored = {}
    for sentence_id, claim in anchors:
        anchored.setdefault(sentence_id, set()).add(claim.value)
    flagged = {}
    for item in extraction.unparsed:
        idx, quantity = (item, None) if isinstance(item, int) else (item.sentence, item.quantity)
        if quantity is not None and quantity.casefold() not in lines[idx].casefold():
            # Misplaced quote: covered only if every sentence that contains it anchors it.
            holders = [i for i, line in enumerate(lines) if quantity.casefold() in line.casefold()]
            if holders and all(_covered(quantity, lines[i], anchored.get(i, set())) for i in holders):
                continue
            words = _NUMBER_WORD.findall(quantity)     # digits in the brief are always anchored by code
            if not holders and not any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", lines[idx], re.IGNORECASE)
                                       for w in words):
                continue        # a quote whose quantity is not in the brief at all: an extractor error
            flagged.setdefault(idx, quantity)
        elif quantity is None or not _covered(quantity, lines[idx], anchored.get(idx, set())):
            flagged.setdefault(idx, quantity)
    for idx, quantity in sorted(flagged.items()):
        claim = Claim(lines[idx], number=quantity, cited_evidence=citations(lines[idx]))
        findings.append(Finding(claim, "unsupported", "The sentence asserts a quantity without a numeric anchor"
                                + (f": {quantity!r}" if quantity else "")))
    for context in extraction.directional:
        line = lines[context.sentence]
        claim = Claim(line, entity=context.entity, direction=context.direction, cited_evidence=citations(line),
                      field=context.field, kind="direction")
        scope = _segment_scope(claim, cited_segments(claim)) or context.scope
        group = verify_group(claim, scope, evidence)
        findings.append(replace(group, scope=tuple(scope)) if group else verify_claim(claim, evidence))

    findings.extend(_wording_findings(lines, evidence, {e['id']: e['output'] for e in ledger.entries}))
    causal = set(extraction.causal) | {idx for idx, line in enumerate(lines) if has_causal_language(line)}
    pending = {}
    for idx in sorted(causal):
        claim = Claim(lines[idx], cited_evidence=citations(lines[idx]), kind="causal")
        if claim.cited_evidence and all(eid in evidence for eid in claim.cited_evidence):
            pending[idx] = claim
        else:
            findings.append(verify_claim(claim, evidence))
    if not pending:
        return findings, None

    entries = {entry["id"]: entry["output"] for entry in ledger.entries}
    payload = [{"id": idx, "claim": claim.text, "evidence": {eid: entries[eid] for eid in claim.cited_evidence}}
               for idx, claim in pending.items()]
    try:
        judged = _request(invoke, "entailment", _JUDGE, payload, Judgments)
        if sorted(j.id for j in judged.judgments) != sorted(pending):
            raise ValueError("each causal claim must have exactly one judgment")
    except CostCapExceeded as error:
        findings.extend(Finding(claim, "unsupported", "Cost cap stopped causal verification")
                        for claim in pending.values())
        return findings, str(error)
    except ModelCallFailed as error:
        findings.extend(Finding(claim, "unsupported", str(error)) for claim in pending.values())
        return findings, str(error)
    except ValueError as error:
        findings.extend(Finding(claim, "unsupported", f"Invalid or incomplete causal judgment ({_brief_error(error)})")
                        for claim in pending.values())
        return findings, None
    findings.extend(verify_claim(pending[j.id], evidence, (j.supported, j.reason)) for j in judged.judgments)
    return findings, None
