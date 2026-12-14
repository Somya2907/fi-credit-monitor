"""Extract literal numbers and citations, then resolve claim context with a model."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Direction = Literal["up", "down", "flat"]
Unit = Literal["usd", "usd_mm", "usd_bn", "bp", "pct", "y", "x", "count"]

_CITE = re.compile(r"\[(E\d+(?:\s*[,;]\s*E\d+)*)\]", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<!\bInc\.)(?<!\bCo\.)(?<!\bCorp\.)(?<!\bLtd\.)(?<!\bU\.S\.)(?<!\bvs\.)"
                       r"(?<=[.!?])\s+(?!\[E\d)(?=\S)", re.IGNORECASE)
_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_LABEL = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}s\d{1,2}s|(?:8-K|10-[KQ]|20-F|40-F|6-K)s?|day[- ]?\d)\b"
    rf"|\b(?:\d{{1,2}}\s+{_MONTH}|{_MONTH}\s+\d{{1,2}}),?\s+\d{{4}}\b"
    r"|\b\d+(?:\.\d+)?[- ](?:year|month)(?=\s+(?:Treasury|rate|yield|bond|note|tenor|point)\b)",
    re.IGNORECASE,
)
_NUMBER = re.compile(
    r"(?<![\w.$])(?P<sign>[-+−])?\s*(?P<dollar>\$)?(?P<currency_sign>(?<=\$)[-+−])?"
    r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:\s*(?P<suffix>%|basis points?\b|bps?\b|percent\b|years?\b|yrs?\b|"
    r"bn\b|billions?\b|mm\b|millions?\b|×|[xym]\b))?(?![\w.](?!\s|$))",
    re.IGNORECASE,
)
_RANGE_DASH = re.compile(r"(?<=\d)-(?=\d)")
_BOUND_BEFORE = re.compile(r"(?:≤|<=|<|\bno more than|\bat most|\bup to|\bwithin|\bless than|\bunder)\s*$",
                           re.IGNORECASE)
_DURATION_BEFORE = re.compile(r"\bduration\b[^\d.!?;]{0,30}$", re.IGNORECASE)
_DURATION_AFTER = re.compile(r"^[\s-]*(?:modified\s+|effective\s+)?duration\b", re.IGNORECASE)
_CAUSE = re.compile(
    r"\b(?:due to|because|owing to|(?:driven|explained|caused|offset|led) by|contribut\w*|"
    r"reflect(?:s|ed|ing)|as a result|attribut\w*|(?:benefit|drag) from|thanks to|driv(?:er|ers)|"
    r"spark(?:s|ed)|trigger(?:s|ed)|stem(?:s|med|ming) from|amid|on the back of|in response to|"
    r"in the wake of|following (?:a|an|the)|after (?:a|an|the|weaker|stronger|softer|hotter|firmer))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Claim:
    text: str
    value: float | None = None
    unit: Unit | None = None
    entity: str | None = None
    direction: Direction | None = None
    cited_evidence: tuple[str, ...] = ()
    field: str | None = None
    number: str | None = None
    kind: Literal["numeric", "direction", "causal"] = "numeric"
    range_part: Literal["low", "high", "max"] | None = None   # "4–5 bp" endpoints; "≤1 bp" is a max
    before: str = ""        # the text just before and after the number, for wording checks
    after: str = ""


class NumericContext(BaseModel):
    model_config = ConfigDict(extra="ignore")    # a stray key ("unit") must not void the extraction
    anchor: int
    field: str = ""          # a hint; range endpoints are often given only a scope
    entity: str | None = None
    direction: Direction | None = None
    scope: list[str] = Field(default_factory=list)   # range endpoints: every field the range covers


class DirectionContext(BaseModel):
    model_config = ConfigDict(extra="ignore")
    field: str = ""
    sentence: int
    entity: str | None = None
    direction: Direction
    scope: list[str] = Field(default_factory=list)   # a group ("the front end"): every field it covers


class UnparsedQuantity(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sentence: int
    quantity: str           # the exact words in the sentence, so code can check the report


class Extraction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    numeric: list[NumericContext]
    directional: list[DirectionContext]
    causal: list[int]
    unparsed: list[UnparsedQuantity | int] = Field(default_factory=list)

    @field_validator("directional", mode="before")
    @classmethod
    def _drop_directionless(cls, items):
        """A directional claim with no direction (null, or a word outside up/down/flat) says
        nothing checkable: drop it alone rather than void the whole extraction. Its sentence's
        numbers are still checked through their anchors."""
        if not isinstance(items, list):
            return items
        return [i for i in items if not isinstance(i, dict) or i.get("direction") in ("up", "down", "flat")]


def sentences(text: str) -> list[str]:
    result = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            result.extend(_SENTENCE.split(line))
        elif re.search(r"\d", line.lstrip("# ")):
            result.append(line.lstrip("# "))
    return result


def citations(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(eid.upper() for group in _CITE.findall(text)
                               for eid in re.split(r"\s*[,;]\s*", group)))


def has_causal_language(text: str) -> bool:
    return bool(_CAUSE.search(text))


def _unit(suffix: str, currency: bool) -> Unit:
    if suffix in ("bn", "billion", "billions"):
        return "usd_bn"
    if suffix in ("mm", "m", "million", "millions"):
        return "usd_mm"
    if currency:
        return "usd"
    if suffix.startswith(("bp", "basis")):
        return "bp"
    if suffix in ("%", "percent"):
        return "pct"
    if suffix.startswith("y"):
        return "y"
    if suffix in ("x", "×"):
        return "x"
    return "count"


def extract_numbers(text: str) -> list[Claim]:
    """Return numeric anchors in order. Tenors and filing names are context."""
    body = _CITE.sub(" ", text)
    body = _LABEL.sub(" ", body)
    body = _RANGE_DASH.sub("–", body)
    body = re.sub(r"(?<![\w.])–(?=\$?\d)", "−", body)    # "–2.03x": an en dash used as a minus sign
    matches = list(_NUMBER.finditer(body))
    claims, ranged = [], set()

    def range_gap(index: int) -> bool:
        """'4–5 bp', '0 to 1 bp' (the first number has no unit; '1 bp to 14 bp' is a move to a
        level) and 'between 0 bp and 1 bp'."""
        if index + 1 >= len(matches):
            return False
        match, nxt = matches[index], matches[index + 1]
        gap = body[match.end():nxt.start()].strip().lower()
        if gap == "–" or (gap == "to" and not match["suffix"]):
            return True
        return gap == "and" and bool(re.search(r"\bbetween\s*$", body[:match.start()], re.IGNORECASE))

    for index, match in enumerate(matches):
        suffix = (match["suffix"] or "").lower()
        currency = bool(match["dollar"])
        if suffix in ("y", "m") and not currency:
            short_duration = suffix == "y" and (
                _DURATION_BEFORE.search(body[:match.start()]) or _DURATION_AFTER.search(body[match.end():])
            )
            if not short_duration:
                continue
        if range_gap(index):
            next_number = matches[index + 1]
            if not suffix:
                suffix = (next_number["suffix"] or "").lower()
                currency = currency or bool(next_number["dollar"])
            ranged.add(index + 1)
        amount = float(match["amount"].replace(",", ""))
        if (match["sign"] or match["currency_sign"]) in ("-", "−"):
            amount = -amount
        if index + 1 in ranged and range_gap(index):
            part = "low"
        elif index in ranged:
            part = "high"
        else:
            part = "max" if _BOUND_BEFORE.search(body[:match.start()]) else None
        claims.append(Claim(text, amount, _unit(suffix, currency), cited_evidence=citations(text),
                            number=match[0].strip(), range_part=part,
                            before=body[max(0, match.start() - 30):match.start()], after=body[match.end():match.end() + 8]))
    return claims
