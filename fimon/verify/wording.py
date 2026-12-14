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
  cited levels. A change net of the Treasury basis joined to a raw level fails;
* superlatives: "most stressed" ranks on nothing the evidence measures (unsupported), while
  "largest tightener" or "largest key-rate DV01 in the 20y and 30y" name a metric whose
  ranking the verifier checks against the cited values.
"""
from __future__ import annotations

import re

_TENOR = r"\d+[ymYM]"
_TENOR_BEFORE = re.compile(rf"(?<![\w.~])({_TENOR})\b(?P<gap>[^\d;,]{{0,14}})$")
_APPROX = r"(?:≈|~|about\s+|around\s+|roughly\s+|approx\.?\s+)"
# '$290.4mm 2y' or a tenor alone in brackets: '1.4 bp (≈1y)'. Not '+1 bp (1M through 1y)',
# which opens a span.
_TENOR_AFTER = re.compile(rf"^ (?:\((?P<approx>{_APPROX})?(?P<t1>{_TENOR})\)|(?P<t2>{_TENOR})\b)")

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
    """The tenor a number is written against: '$290.4mm 2y', '1.4 bp (≈1y)' or '3y fell 1 bp'.
    An approximate tenor ('≈1y', '~15y') comes back as '≈1y': it names the nearest bucket."""
    if m := _TENOR_AFTER.match(after):
        return ("≈" if m["approx"] else "") + (m["t1"] or m["t2"]).lower()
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


# Superlatives. Evaluative ones rank on a judgement the tools don't compute.
_EVALUATIVE = re.compile(
    r"\b(?:(?:most|least)\s+(?:stressed|vulnerable|at[- ]risk|risky|troubled|fragile|concerning|distressed)"
    r"|riskiest|(?:weakest|strongest)\s+(?:credits?|names?|issuers?|balance\s+sheets?))\b", re.IGNORECASE)
_SUPER = r"largest|biggest|heaviest|highest|greatest|standout|top|widest|lowest|weakest|smallest"
# (pattern, field pattern, 'max'|'min'): the metric a superlative ranks on.
_RANKED = [
    (rf"\b(?:{_SUPER})\s+(?:\w+\s+)?tighteners?\b|\btightened\s+(?:the\s+)?most\b", r"(?:^|\.)change_bp$", "min"),
    (rf"\b(?:{_SUPER})\s+(?:\w+\s+)?wideners?\b|\bwidest\s+movers?\b|\bwidened\s+(?:the\s+)?most\b",
     r"(?:^|\.)change_bp$", "max"),
    (rf"\b(?:{_SUPER})\s+key[- ]rate\b|\bkey[- ]rate\s+(?:dv01\s+)?(?:\w+\s+){{0,2}}(?:{_SUPER})\b",
     r"key_rate_dv01", "max"),
    (rf"\b(?:{_SUPER})\s+(?:watchlist\s+name|issuer|position|weight)\b", r"lqd_weight_pct$", "max"),
    (r"\b(?:highest|most)\s+(?:leverage|leveraged)\b", r"debt_to_ebitda_x$", "max"),
    (r"\b(?:lowest|weakest)\s+(?:interest\s+)?coverage\b", r"interest_coverage_x$", "min"),
]
_CLAUSE_BREAK = re.compile(r";|\bwhile\b|\bwhereas\b|\bbut\b", re.IGNORECASE)


def evaluative_superlatives(sentence: str) -> list[str]:
    """'most stressed', 'riskiest': superlatives the evidence has no ranking for."""
    return [m[0] for m in _EVALUATIVE.finditer(sentence)]


def ranked_superlatives(sentence: str) -> list[dict]:
    """Superlatives that rank on a metric: the phrase, the clause it governs, the field pattern
    and whether the subject should hold the largest or smallest value."""
    out = []
    for pattern, field, extreme in _RANKED:
        for m in re.finditer(pattern, sentence, re.IGNORECASE):
            starts = [0] + [b.end() for b in _CLAUSE_BREAK.finditer(sentence) if b.end() <= m.start()]
            ends = [b.start() for b in _CLAUSE_BREAK.finditer(sentence) if b.start() >= m.end()] + [len(sentence)]
            out.append({"phrase": m[0], "clause": sentence[max(starts):min(ends)], "field": field, "extreme": extreme})
    return out


def tenor_years(label: str) -> float | None:
    """'3M' -> 0.25, '10y' -> 10.0, '0.949y' or '0.949' (a maturity bucket) -> 0.949."""
    m = re.fullmatch(r"\s*≈?(\d+(?:\.\d+)?)\s*([ymYM]?)\s*", str(label))
    if not m:
        return None
    return float(m[1]) / 12 if m[2] in ("m", "M") else float(m[1])


_SPAN = re.compile(
    rf"(?:\bfrom\s+(?:the\s+)?(?P<a>{_TENOR})\s+(?:through|to|thru)\s+(?:the\s+)?(?P<b>{_TENOR})\b"
    rf"|\b(?P<c>{_TENOR})\s*[–-]\s*(?P<d>{_TENOR})\b"
    rf"|\b(?P<c2>{_TENOR})\s+(?:through|thru)\s+(?P<d2>{_TENOR})\b"
    rf"|\bfrom\s+(?:the\s+)?(?P<e>{_TENOR})\s+(?:out(?:ward)?|onward|and\s+(?:longer|beyond|out))\b)",
    re.IGNORECASE)


def tenor_span(clause: str, near: tuple[int, int] | None = None) -> tuple[float, float] | None:
    """The tenors a range or group statement covers, when the text names them:
    'from 2y through 30y', '2y–30y', '2y through 30y', 'from 1y outward' (no upper end).
    With `near` (the range's start and end in the clause), the span closest to it wins,
    preferring one written after it: '... (1M–6M) and fell 4–5 bp from 2y through 30y'."""
    spans = list(_SPAN.finditer(clause))
    if not spans:
        return None
    if near is None:
        m = spans[0]
    else:
        start, end = near
        m = min(spans, key=lambda s: s.start() - end if s.start() >= end else 1000 + start - s.end())
    if m["e"]:
        return tenor_years(m["e"]), float("inf")
    a, b = (m["a"], m["b"]) if m["a"] else (m["c"], m["d"]) if m["c"] else (m["c2"], m["d2"])
    lo, hi = tenor_years(a), tenor_years(b)
    return (min(lo, hi), max(lo, hi)) if lo is not None and hi is not None else None


def clause_around(sentence: str, phrase: str) -> str:
    """The clause of a sentence (split at ';' and 'while') that contains phrase."""
    for part in re.split(r";|\bwhile\b|\bwhereas\b", sentence):
        if phrase and phrase in part:
            return part
    return sentence


_FLAT_TO = re.compile(r"\b(?:unchanged|flat)\s+to\s+(?:(?P<word>up|down)\s+)?(?P<num>[-+−]?\d+(?:\.\d+)?)\s*bp",
                      re.IGNORECASE)


def flat_to(sentence: str) -> float | None:
    """'unchanged to +1 bp', 'flat to up 1 bp', 'flat to -2 bp': the far end of a range that
    starts at zero (signed). None if the sentence has no such phrase."""
    m = _FLAT_TO.search(sentence)
    if not m:
        return None
    value = float(m["num"].replace("−", "-"))
    if m["word"] and m["word"].lower() == "down":
        value = -abs(value)
    return value
