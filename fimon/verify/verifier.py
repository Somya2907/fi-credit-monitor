"""Verify extracted claims against cited ledger records and judge causal entailment."""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, replace
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from ..agents.ledger import CostCapExceeded, EvidenceLedger
from ..agents.llm import ModelCallFailed
from .claims import Claim, Extraction, Unit, citations, extract_numbers, has_causal_language, sentences

_ENTITY_FIELDS = ("issuer", "ticker", "sec_title", "sector", "tenor", "asset_type", "name")
_TENOR = re.compile(r"(?<!\d)(?:\d+(?:\.\d+)?[ym]|\d+s\d+s)(?!\d)", re.IGNORECASE)
_UNITS: tuple[Unit, ...] = ("usd_mm", "usd_bn", "usd", "bp", "pct", "y", "x")
_TEXT_FIELDS = {"notes", "rules", "universe", "description"}
_SIGNED_FIELD = re.compile(r"change|pnl|shock|shift|residual|treasury_basis|^portfolio\.|^by_sector\.|^by_asset_type\.")

_EXTRACT = """Identify claim context in a portfolio brief. The literal numeric anchors and
sentence citations were parsed by code. Return compact JSON with keys numeric, directional,
causal and unparsed.
* numeric: one object for every supplied anchor, with anchor (its ID), field (the most
specific dot-separated output field shown in its cited entry, or "" if none), entity
(the exact issuer, ticker, sector or tenor stated in the claim, or null), direction
("up", "down", "flat" or null). A direction refers to the sign of a change. Use null
for levels, even in phrases such as "rose to". A count is separate from a price or spread.
Gains and widening are up. Losses and tightening are down. Omit null fields.
* directional: objects with sentence (its ID), field, entity, direction. Include changes
stated without a numeric magnitude or changes described by "rose to" and similar phrases.
Select a change field rather than a level field. Omit directions already captured by a
numeric anchor. For a range with two quoted endpoints, identify each endpoint's field.
* causal: sentence IDs that state a cause, attribution, driver or analytical explanation.
* unparsed: sentence IDs asserting a numeric quantity not covered by the supplied anchors,
including quantities spelled out in words. Exclude dates, tenor labels, names and form titles.
Copy entity names from the brief, never from the evidence. Report the actual direction
asserted in the brief. Never correct the brief or invent claim values or citations."""

_JUDGE = """Assess whether the cited evidence entails each portfolio-brief explanation.
Use only the evidence supplied for that explanation. An attribution component can support
a claim about portfolio P&L; a spread move alone cannot establish a news or issuer-level
cause. Mark unsupported any explanation that requires new facts, inference about news or
calculations not supplied by the engine. Return only JSON with key judgments, an array of
objects with id, supported (boolean) and reason (a short evidence-based sentence)."""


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

    def report(self) -> dict:
        return {**asdict(self.claim), "status": self.status, "reason": self.reason}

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
                "note", "notes", "bond", "bonds", "tenor", "point", "the"}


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
    candidates = [item for eid in claim.cited_evidence for item in evidence[eid]]
    # The extracted field is a hint. If it names no field of the cited entries (empty, or a
    # field from another entry's layout), check the claim against every value of the cited
    # entries instead: unit, entity, direction and value must still match.
    if claim.field:
        named = [item for item in candidates if item.field.casefold() == claim.field.casefold()]
        candidates = named or candidates
    if claim.unit:
        candidates = [item for item in candidates if item.unit == claim.unit]
    if not candidates:
        return Finding(claim, "mismatch", "The cited output has no matching field and unit")
    if claim.entity:
        entity = _entity_key(claim.entity)
        candidates = [item for item in candidates if any(_entity_key(label) == entity for label in item.entities)]
        if not candidates:
            return Finding(claim, "mismatch", f"The cited record does not match {claim.entity}")
    if claim.direction:
        candidates = [item for item in candidates
                      if _SIGNED_FIELD.search(item.field) and _direction(item.value) == claim.direction]
        if not candidates:
            return Finding(claim, "mismatch", "The claimed direction disagrees with the signed evidence")
    if claim.value is not None and not any(_matches(claim, item) for item in candidates):
        return Finding(claim, "mismatch", "The claimed value is outside the tolerance of the cited field")
    return Finding(claim, "verified", "The cited field supports the claim")


def _request(invoke, stage: str, instructions: str, payload, schema):
    response = invoke(stage, [SystemMessage(instructions),
                              HumanMessage(json.dumps(payload, separators=(",", ":")))])
    text = str(response.text).strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return schema.model_validate_json(text)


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
        contexts = {c.anchor: c for c in extraction.numeric}
        if sorted(c.anchor for c in extraction.numeric) != list(range(len(anchors))):
            raise ValueError("each numeric anchor must have exactly one interpretation")
        ids = [c.sentence for c in extraction.directional] + extraction.causal + extraction.unparsed
        if any(idx < 0 or idx >= len(lines) for idx in ids):
            raise ValueError("unknown sentence")
    except CostCapExceeded as error:
        return [Finding(Claim(draft), "unsupported", "Cost cap stopped claim extraction")], str(error)
    except ModelCallFailed as error:
        return [Finding(Claim(draft), "unsupported", str(error))], str(error)
    except ValueError:
        return [Finding(Claim(draft), "unsupported", "Invalid or incomplete structured claim extraction")], None

    findings = []
    for idx, (_, claim) in enumerate(anchors):
        context = contexts[idx]
        claim = replace(claim, field=context.field, entity=context.entity, direction=context.direction)
        findings.append(verify_claim(claim, evidence))
    for idx in sorted(set(extraction.unparsed)):
        claim = Claim(lines[idx], cited_evidence=citations(lines[idx]))
        findings.append(Finding(claim, "unsupported", "The sentence asserts a quantity without a numeric anchor"))
    for context in extraction.directional:
        line = lines[context.sentence]
        claim = Claim(line, entity=context.entity, direction=context.direction, cited_evidence=citations(line),
                      field=context.field, kind="direction")
        findings.append(verify_claim(claim, evidence))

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
    except ValueError:
        findings.extend(Finding(claim, "unsupported", "Invalid or incomplete causal judgment")
                        for claim in pending.values())
        return findings, None
    findings.extend(verify_claim(pending[j.id], evidence, (j.supported, j.reason)) for j in judged.judgments)
    return findings, None
