"""Deterministic wording checks that do not rely on the claim extractor.

The verifier's extractor (an LLM) interprets each number. These rules read what the text
itself says next to a number and override or add to that interpretation:

* tenor binding: "3y fell 1 bp", "$290.4mm 2y": the number belongs to that tenor;
* verb direction: "rose 3–5 bp" is up, "cost $0.71mm" is down; a verb that contradicts an
  explicit sign ("cost +$2.91mm", "widened −1.5 bp") is a mismatch by itself;
* "fell to $129.54bn from $92.57bn": the two levels must move the way the verb says;
* move phrases without numbers ("spread tightening", "Treasury basis richened"): checked
  against the cited spread or basis change fields;
* "tightened 13.2 bp to 372.9 bp": a change joined to a level must equal the move between the
  cited levels. A change net of the Treasury basis joined to a raw level fails.
"""
from __future__ import annotations

import re

_TENOR = r"\d+[ymYM]"
_TENOR_BEFORE = re.compile(rf"(?<![\w.~])({_TENOR})\b(?P<gap>[^\d;,]{{0,14}})$")
_TENOR_AFTER = re.compile(rf"^ ({_TENOR})\b")

# Direction verbs. P&L verbs apply to dollar amounts; move verbs to bp, %, x and counts.
_PNL_UP = r"added|adds|gained|gains|contributed|contributes|earned|generat\w+"
_PNL_DOWN = r"cost|costs|costing|lost|loses|subtracted|detracted|dragged"
_MOVE_UP = r"rose|rises|rising|increased|grew|up|widened|widening|widens|steepened|cheapened|cheapening"
_MOVE_DOWN = r"fell|falls|falling|declined|decreased|down|tightened|tightening|tightens|narrowed|compressed|" \
             r"flattened|richened|richening"
_VERB_BEFORE = re.compile(rf"\b(?P<verb>{_PNL_UP}|{_PNL_DOWN}|{_MOVE_UP}|{_MOVE_DOWN})"
                          rf"(?:\s+(?:by|of|about|roughly|another|a further))?\s*\(?$", re.IGNORECASE)
_UP = re.compile(rf"^(?:{_PNL_UP}|{_MOVE_UP})$", re.IGNORECASE)
_PNL = re.compile(rf"^(?:{_PNL_UP}|{_PNL_DOWN})$", re.IGNORECASE)

_NUM = r"[-+−]?\$?\d[\d,]*(?:\.\d+)?\s*(?:%|bp|bps|x|×|mm|bn)?"
_TO_FROM = re.compile(rf"\b(?P<verb>{_MOVE_UP}|{_MOVE_DOWN})\s+to\s+(?P<a>{_NUM})\s+from\s+(?P<b>{_NUM})",
                      re.IGNORECASE)
_UP_FROM = re.compile(rf"(?P<a>{_NUM}),?\s+(?P<verb>up|down)\s+from\s+(?P<b>{_NUM})", re.IGNORECASE)

# Credit spread and Treasury basis moves stated in words.
_SPREAD_SUBJECT = r"(?:credit|corporate|ig)\s+spreads?|spreads?(?=\s+(?:widening|tightening))"
_BASIS_SUBJECT = r"treasury\s+basis|basis|treasury\s+cash(?:\s+prices)?|cash\s+(?:treasury\s+)?prices"
_MOVE_WORD = r"widen\w*|tighten\w*|cheapen\w*|richen\w*"
_MOVE_PHRASE = re.compile(rf"\b(?P<subject>{_SPREAD_SUBJECT}|{_BASIS_SUBJECT})\s+(?:\w+\s+){{0,1}}?(?P<word>{_MOVE_WORD})\b",
                          re.IGNORECASE)


def _value(text: str) -> float:
    return float(re.sub(r"[^\d.]", "", text.replace(",", "")) or 0)


def bound_tenor(before: str, after: str) -> str | None:
    """The tenor a number is written against: '$290.4mm 2y' or '3y fell 1 bp'."""
    if m := _TENOR_AFTER.match(after):
        return m[1].lower()
    if m := _TENOR_BEFORE.search(before):
        return m[1].lower()
    return None


def verb_direction(before: str, unit: str | None) -> tuple[str, str] | None:
    """(verb, 'up'|'down') for a verb directly before a number, if the verb applies to the
    number's unit. A verb followed by 'to' or 'from' introduces a level, not a change."""
    m = _VERB_BEFORE.search(before)
    if not m:
        return None
    verb = m["verb"]
    is_dollar = (unit or "").startswith("usd")
    if bool(_PNL.match(verb)) != is_dollar:
        return None
    return verb, "up" if _UP.match(verb) else "down"


def sign_conflict(number: str, direction: str) -> bool:
    """An explicit sign that contradicts the verb: 'cost +$2.91mm', 'widened −1.5 bp'."""
    sign = number.lstrip("$")[:1]
    return (sign == "+" and direction == "down") or (sign in "-−" and sign != "" and direction == "up")


def level_conflicts(sentence: str) -> list[str]:
    """'fell to $129.54bn from $92.57bn' and '4.33x, down from 3.88x' must move as stated."""
    out = []
    for m in [*_TO_FROM.finditer(sentence), *_UP_FROM.finditer(sentence)]:
        a, b = _value(m["a"]), _value(m["b"])
        up = bool(_UP.match(m["verb"]))
        if a != b and (a > b) != up:
            out.append(f"'{m[0]}' says {'up' if up else 'down'}, but {m['a'].strip()} vs {m['b'].strip()} is not")
    return out


def move_phrases(sentence: str) -> list[tuple[str, str, str]]:
    """(phrase, 'spread'|'basis', 'up'|'down') for spread and basis moves stated in words.
    Widening and cheapening are up (spread or basis bp rise); tightening and richening down."""
    out = []
    for m in _MOVE_PHRASE.finditer(sentence):
        kind = "basis" if re.search(r"basis|cash", m["subject"], re.IGNORECASE) else "spread"
        up = re.match(r"widen|cheapen", m["word"], re.IGNORECASE) is not None
        out.append((m[0], kind, "up" if up else "down"))
    return out


_BP = r"(?P<{0}>[-+−]?\d[\d,]*(?:\.\d+)?)\s*(?:bp|bps)\b"
_CHANGE_TO_LEVEL = re.compile(
    rf"\b(?P<verb>{_MOVE_UP}|{_MOVE_DOWN})\s+(?:by\s+)?{_BP.format('change')}"
    rf"(?:\s*,?\s*from\s+{_BP.format('start')})?\s*,?\s*to\s+{_BP.format('end')}", re.IGNORECASE)


def decimals(text: str) -> int:
    return len(text.split(".")[1]) if "." in text else 0


def change_to_level(sentence: str) -> list[dict]:
    """'tightened 13.2 bp to 372.9 bp' (optionally 'from 383.8 bp'): the change and the levels it
    joins, with signs from the verb. Values keep their written precision for rounding tolerance."""
    out = []
    for m in _CHANGE_TO_LEVEL.finditer(sentence):
        up = bool(_UP.match(m["verb"]))
        change = _value(m["change"])
        out.append({"phrase": m[0], "change": change if up else -change, "change_dp": decimals(m["change"]),
                    "start": _value(m["start"]) if m["start"] else None,
                    "end": _value(m["end"]), "end_dp": decimals(m["end"])})
    return out
