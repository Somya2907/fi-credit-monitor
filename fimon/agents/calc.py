"""calc: arithmetic over numbers already in the evidence ledger.

The writer may not compute. When a brief needs a figure no tool returns (a difference
of two P&L components, a share of the total, how many tenors fell), the monitor asks
calc for it. Inputs are references to earlier evidence entries, never typed-in numbers,
so every result traces to tool outputs, and the result is itself a ledger entry the
writer cites and the verifier checks.

Expressions are parsed with `ast` and only a small grammar is evaluated: + - * /,
unary minus, parentheses, the functions in FUNCS, names bound to inputs, and the
constants in CONSTANTS (for unit scaling and percentages). Units are tracked alongside
values, so adding bp to $mm or calling a $ amount "bp" is rejected.
"""
from __future__ import annotations

import ast
import math
import re

from ..verify.verifier import _ENTITY_FIELDS, _SIGNED_FIELD, _field_unit

UNITS = ("usd_mm", "usd", "usd_bn", "bp", "pct", "x", "y", "count")
FUNCS = ("abs", "min", "max", "sum", "mean", "count", "count_pos", "count_neg", "round")
CONSTANTS = (0, 1, 2, 100, 1000, 1e6, 1e9)
DECIMALS = {"usd_mm": 3, "usd": 0, "usd_bn": 2, "bp": 1, "pct": 2, "x": 2, "y": 2}
_MONEY = {"usd": 0, "usd_mm": 6, "usd_bn": 9}
_SCALE = {1000: 3, 1e6: 6, 1e9: 9}
_INDEX = re.compile(r"\[(\*|-?\d+)\]")
SCALAR, RATIO, LABEL = "scalar", "ratio", "label"
# Dicts whose keys name a record (the verifier labels their values by key)
_KEYED = {"by_sector": "sector", "by_asset_type": "asset_type", "pnl_by_asset_type_usd_mm": "asset_type"}


class CalcError(ValueError):
    """The expression, a reference or a unit is not acceptable; the message says why."""


# --------------------------------------------------------------------------- references
def resolve(output, path: str):
    """Value at `path` in a tool output. Keys are matched longest first, so keys that
    contain dots ("0.5") work; [N] indexes a list, [*] maps the rest over every item.
    Returns (value, keys) where keys are the dict keys walked (for the unit)."""
    value, keys, _ = _walk(output, path)
    return value, keys


def record_labels(output, path: str) -> dict:
    """The record a referenced value belongs to, as the verifier would label it:
    entity fields (issuer, ticker, sector, ...) of the innermost dict on the path that has
    any, or the key under by_sector / by_asset_type. Empty for [*] (one label per item)."""
    return _walk(output, path)[2]


def _walk(output, path: str):
    obj, rest, keys, labels = output, path.strip(), [], {}
    while rest:
        if rest.startswith("["):
            m = _INDEX.match(rest)
            if not m:
                raise CalcError(f"bad index at {rest!r}")
            if not isinstance(obj, list):
                raise CalcError(f"{rest!r}: not a list")
            rest = rest[m.end():].removeprefix(".")
            if m[1] == "*":
                found = [resolve(item, rest) if rest else (item, []) for item in obj]
                return [v for v, _ in found], keys + (found[0][1] if found else _keys_of(rest)), {}
            try:
                obj = obj[int(m[1])]
            except IndexError:
                raise CalcError(f"index {m[1]} out of range (list of {len(obj)})") from None
            continue
        if not isinstance(obj, dict):
            raise CalcError(f"{rest!r}: not an object")
        labels = {k: obj[k] for k in _ENTITY_FIELDS if obj.get(k)} or labels
        hits = [k for k in map(str, obj) if rest == k or rest.startswith(k + ".") or rest.startswith(k + "[")]
        if not hits:
            raise CalcError(f"no key {rest!r}; keys here: {list(obj)[:25]}")
        k = max(hits, key=len)
        if keys and keys[-1] in _KEYED:
            labels = {_KEYED[keys[-1]]: k}
        obj, rest = obj[k], rest[len(k):].removeprefix(".")
        keys.append(k)
    if isinstance(obj, dict):                   # an object stands for the list of its values
        labels = {}
    return obj, keys, labels


def _keys_of(rest: str) -> list[str]:
    return [k for k in _INDEX.sub("", rest).split(".") if k]


def ref_unit(output: dict, keys: list[str]) -> str:
    """Unit of a referenced value, by the verifier's own rule (key suffixes)."""
    if not keys:
        return "count"
    return _field_unit(keys[-1], tuple(keys[:-1]), output.get("change_units", {}) if isinstance(output, dict) else {})


def bind(value, unit: str):
    """An input as the evaluator sees it: a number, or a list of numbers or labels."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, bool) or value is None:
        raise CalcError("the referenced value is not a number")
    if isinstance(value, (int, float)):
        return float(value), unit
    if isinstance(value, list):
        if value and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            return [float(v) for v in value], unit
        return value, LABEL
    raise CalcError("the referenced value is not a number or a list")


# --------------------------------------------------------------------------- evaluator
def evaluate(expression: str, env: dict[str, tuple]) -> tuple[float, str]:
    """(value, unit) of `expression`; env maps names to (value, unit) from `bind`."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as e:
        raise CalcError(f"not a valid expression: {e.msg}") from None
    value, unit = _eval(tree.body, env)
    if isinstance(value, list):
        raise CalcError("the result is a list: reduce it with sum, mean, min, max or count")
    if not math.isfinite(value):
        raise CalcError("the result is not finite")
    return value, unit


def _eval(node, env):
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise CalcError(f"unknown name {node.id!r}; inputs: {sorted(env)}")
        return env[node.id]
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)) or node.value not in CONSTANTS:
            raise CalcError(f"constant {node.value!r} not allowed: numbers come from inputs "
                            f"(constants allowed for scaling only: {', '.join(f'{c:g}' for c in CONSTANTS)})")
        return float(node.value), SCALAR
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v, u = _number(node.operand, env)
        return (-v if isinstance(node.op, ast.USub) else v), u
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        return _binop(node.op, _number(node.left, env), _number(node.right, env))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS and not node.keywords:
        return _call(node.func.id, node.args, env)
    raise CalcError(f"not allowed: {ast.unparse(node)!r} (allowed: + - * / ( ), {', '.join(FUNCS)})")


def _number(node, env):
    v, u = _eval(node, env)
    if isinstance(v, list):
        raise CalcError(f"{ast.unparse(node)!r} is a list: reduce it with sum, mean, min, max or count")
    return v, u


def _binop(op, left, right):
    (a, ua), (b, ub) = left, right
    if isinstance(op, (ast.Add, ast.Sub)):
        if ua == ub or {ua, ub} == {RATIO, SCALAR}:
            return (a + b if isinstance(op, ast.Add) else a - b), (ua if ua != SCALAR else ub)
        raise CalcError(f"cannot add or subtract {ua} and {ub}: convert to one unit first")
    if isinstance(op, ast.Mult):
        if ua == SCALAR or ub == SCALAR:
            c, u = (a, ub) if ua == SCALAR else (b, ua)
            return a * b, _scaled(u, c, up=False)
        raise CalcError(f"cannot multiply {ua} by {ub}")
    if b == 0:
        raise CalcError("division by zero")
    if ub == SCALAR:
        return a / b, _scaled(ua, b, up=True)
    if ua == ub and ua not in (LABEL, RATIO):
        return a / b, RATIO
    raise CalcError(f"cannot divide {ua} by {ub}: divide quantities in the same unit")


def _scaled(unit: str, c: float, *, up: bool) -> str:
    """Unit after multiplying (up=False) or dividing (up=True) by the constant c."""
    if unit in _MONEY and c in _SCALE:
        power = _MONEY[unit] + (_SCALE[c] if up else -_SCALE[c])
        named = {p: u for u, p in _MONEY.items()}
        if power not in named:
            raise CalcError(f"{unit} scaled by {c:g} is not usd, usd_mm or usd_bn")
        return named[power]
    if c == 100:
        if up and unit == "bp":
            return "pct"
        if not up and unit == RATIO:
            return "pct"
        if not up and unit == "pct":
            return "bp"
    return unit


def _call(name, args, env):
    if name == "round":
        if not 1 <= len(args) <= 2:
            raise CalcError("round(x) or round(x, digits)")
        v, u = _number(args[0], env)
        nd = 0
        if len(args) == 2:
            a = args[1]
            if not (isinstance(a, ast.Constant) and type(a.value) is int and 0 <= a.value <= 4):
                raise CalcError("round's digits must be 0 to 4")
            nd = a.value
        return round(v, nd), u
    vals = [_eval(a, env) for a in args]
    if name in ("count", "count_pos", "count_neg"):
        if len(vals) != 1 or not isinstance(vals[0][0], list):
            raise CalcError(f"{name} takes one list")
        items = vals[0][0]
        if name == "count":
            return float(len(items)), "count"
        if vals[0][1] == LABEL:
            raise CalcError(f"{name} needs a list of numbers")
        return float(sum(1 for v in items if (v > 0 if name == "count_pos" else v < 0))), "count"
    if name == "abs":
        if len(args) != 1:
            raise CalcError("abs takes one number")
        v, u = _number(args[0], env)
        return abs(v), u
    # min, max, sum, mean: one list, or (min/max) several numbers in one unit
    if len(vals) == 1 and isinstance(vals[0][0], list):
        items, unit = vals[0]
        if unit == LABEL:
            raise CalcError(f"{name} needs numbers; the list holds labels or missing values")
    elif name in ("min", "max") and len(vals) >= 2 and not any(isinstance(v, list) for v, _ in vals):
        units = {u for _, u in vals}
        if len(units) != 1:
            raise CalcError(f"{name} over different units: {sorted(units)}")
        items, unit = [v for v, _ in vals], units.pop()
    else:
        raise CalcError(f"{name} takes one list" + (" or several numbers" if name in ("min", "max") else ""))
    if not items:
        raise CalcError(f"{name} of an empty list")
    fn = {"min": min, "max": max, "sum": sum, "mean": lambda xs: sum(xs) / len(xs)}[name]
    return float(fn(items)), unit


def check_unit(inferred: str, declared: str) -> None:
    if inferred == declared or (inferred == RATIO and declared == "x"):
        return
    hint = {RATIO: "a ratio of like units: declare x, or multiply by 100 for pct",
            SCALAR: "only constants: there is no input in it"}.get(inferred, inferred)
    raise CalcError(f"the expression gives {hint}, not {declared}")


def is_signed(keys: list[str]) -> bool:
    """A P&L or change field, whose sign the verifier reads as a direction."""
    return bool(_SIGNED_FIELD.search(".".join(keys)))


def result_signed(expression: str, unit: str, inputs_signed: list[bool]) -> bool:
    """A result is signed if any input is (curve + basis is a P&L), unless it is a count or a magnitude."""
    return unit != "count" and any(inputs_signed) and not re.search(r"\babs\s*\(", expression)


def value_key(unit: str, plural: bool = False, signed: bool = False) -> str:
    """Output key carrying the unit as the verifier reads it ('value' for a count); a
    'signed_' prefix marks a P&L or change, so the verifier checks directions against it."""
    base = ("signed_" if signed and unit not in ("count", LABEL) else "") + ("values" if plural else "value")
    return base if unit in ("count", LABEL) else f"{base}_{unit}"
