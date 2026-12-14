"""5.2 Tool-use gold set: PM questions answered by the agent with tools, scored on tool
selection, arguments, and whether the answer quotes the engine's numbers.

    python -m evals.tool_use --date 2026-12-11

Gold answers are computed by running the gold tool calls on the engine, not written by hand.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from fimon.verify.claims import extract_numbers

from . import PRIVATE, RESULTS, ROOT

SYSTEM = """You answer a portfolio manager's question about a bond portfolio as of {as_of} \
(changes are since {prev}). Use the tools: call the ones you need, with arguments that match \
the question. Quote numbers as the tools return them (you may round); never compute a number \
yourself. Answer in one to three sentences."""
MAX_TURNS = 4


def load_gold(path=ROOT / "tool_gold.jsonl") -> list[dict]:
    return [json.loads(line) for line in open(path) if line.strip()]


def _normalize(tool: str, args: dict) -> dict:
    """Arguments after the schema's defaults, with tenor keys and numbers in one form."""
    from fimon.agents.tools import TOOLS
    schema = TOOLS[tool][0]
    try:
        out = schema.model_validate(args or {}).model_dump()
    except Exception:
        return {"__invalid__": json.dumps(args, sort_keys=True)}
    out.pop("n", None)      # how many movers to list: any n >= 1 returns the same leaders
    if out.get("rate_shifts_bp"):
        out["rate_shifts_bp"] = {f"{float(k):g}": float(v) for k, v in out["rate_shifts_bp"].items()}
    if isinstance(out.get("issuer"), str):
        out["issuer"] = out["issuer"].strip().upper()
    if isinstance(out.get("sector"), str):
        out["sector"] = out["sector"].strip().lower()
    return out


def call_matches(call: dict, accepted: dict) -> tuple[bool, bool]:
    """(tool matches, tool and arguments match)."""
    if call["name"] != accepted["tool"]:
        return False, False
    got, want = _normalize(call["name"], call.get("args")), _normalize(accepted["tool"], accepted["args"])
    return True, got == want


def resolve(output, path: str):
    """'widest.[0].change_bp' -> output['widest'][0]['change_bp']."""
    node = output
    for part in path.split("."):
        if part.startswith("[") and isinstance(node, list):
            node = node[int(part[1:-1])] if len(node) > int(part[1:-1]) else None
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _find(outputs: list[dict], path: str):
    for option in path.split("|"):
        for out in outputs:
            value = resolve(out, option)
            if isinstance(value, (int, float)):
                return option, value
    return path, None


def answer_has(answer: str, value: float) -> bool:
    """The answer quotes the value, allowing rounding and the units the writer may use
    ($655,630 or $655.6k; 834.6mm). The shared claim parser does not read a 'k' suffix, so
    '$656k' is written out as '$656,000' first."""
    answer = re.sub(r"\$(\d+(?:\.\d+)?)\s*k\b", lambda m: f"${float(m[1]) * 1000:,.0f}", answer)
    for claim in extract_numbers(answer):
        quoted = abs(claim.value)
        number = (claim.number or "").replace(",", "")
        decimals = len(m[1]) if (m := re.search(r"\.(\d+)", number)) else 0
        tol = max(abs(value) * 0.005, 0.5 * 10 ** -decimals)
        if abs(quoted - abs(value)) <= tol:
            return True
    return False


def score_question(gold: dict, calls: list[dict], answer: str, gold_outputs: list[dict]) -> dict:
    selected = all(any(call_matches(c, a)[0] for c in calls for a in req) for req in gold["calls"])
    args_ok = all(any(call_matches(c, a)[1] for c in calls for a in req) for req in gold["calls"])
    fields = {}
    for path in gold["answer_fields"]:
        name, value = _find(gold_outputs, path)
        fields[name] = {"value": value, "in_answer": value is not None and answer_has(answer, value)}
    return {"id": gold["id"], "tool_selected": selected, "args_correct": args_ok,
            "answer_correct": all(f["in_answer"] for f in fields.values()) if fields else None,
            "fields": fields, "calls": calls}


def main(argv=None):
    from fimon.agents.ledger import EvidenceLedger, RunGuard
    from fimon.agents.llm import LLMConfig, configure_tracing, make_chat_model
    from fimon.agents.state import load_state
    from fimon.agents.tools import GuardStop, Toolbox, tool_schemas

    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="2026-12-11")
    ap.add_argument("--budget", type=float, default=1.5)
    ap.add_argument("--only", nargs="*", help="question ids")
    args = ap.parse_args(argv)

    cfg = LLMConfig.from_env()
    configure_tracing()
    model = make_chat_model(cfg).bind_tools(tool_schemas())
    state = load_state(date.fromisoformat(args.date))
    cost = RunGuard(cfg.price_in_per_mtok, cfg.price_out_per_mtok, cost_cap_usd=args.budget,
                    cache_read_multiplier=cfg.cache_read_multiplier, cache_write_multiplier=cfg.cache_write_multiplier)
    gold = [g for g in load_gold() if not args.only or g["id"] in args.only]
    rows, t0 = [], time.monotonic()
    for g in gold:
        # Gold outputs: the first accepted call of each requirement, run on the engine.
        gold_box = Toolbox(state, EvidenceLedger(), RunGuard(0, 0, max_tool_calls=20))
        gold_outputs = [gold_box.call(req[0]["tool"], req[0]["args"]).get("output", {}) for req in g["calls"]]
        box = Toolbox(state, EvidenceLedger(), RunGuard(0, 0, max_tool_calls=6))
        messages = [SystemMessage(SYSTEM.format(as_of=state.as_of, prev=state.prev)), HumanMessage(g["question"])]
        calls, answer = [], ""
        for _ in range(MAX_TURNS):
            cost.before_llm()
            response = model.invoke(messages)
            cost.add_usage(response, "tool_use")
            messages.append(response)
            if not response.tool_calls:
                answer = str(response.text)
                break
            for tc in response.tool_calls:
                calls.append({"name": tc["name"], "args": tc.get("args") or {}})
                try:
                    res = box.call(tc["name"], tc.get("args") or {})
                except GuardStop as e:
                    res = {"error": str(e)}
                messages.append(ToolMessage(content=json.dumps(res, default=str), tool_call_id=tc["id"], name=tc["name"]))
        row = score_question(g, calls, answer, gold_outputs)
        rows.append({**row, "question": g["question"], "answer": answer})
        print(f"{g['id']} select={row['tool_selected']!s:5} args={row['args_correct']!s:5} "
              f"answer={row['answer_correct']!s:5} ${cost.cost_usd:.3f}  {g['question'][:60]}")
        gold_box.close(); box.close()

    rate = lambda key: round(sum(bool(r[key]) for r in rows if r[key] is not None) /
                             max(1, sum(r[key] is not None for r in rows)), 3)
    summary = {"model": cfg.model, "date": args.date, "questions": len(rows),
               "tool_selection_accuracy": rate("tool_selected"), "argument_accuracy": rate("args_correct"),
               "answer_numeric_accuracy": rate("answer_correct"),
               "answer_checked": sum(r["answer_correct"] is not None for r in rows),
               "failures": [{"id": r["id"], "tool_selected": r["tool_selected"], "args_correct": r["args_correct"],
                             "answer_correct": r["answer_correct"], "calls": r["calls"]}
                            for r in rows if not (r["tool_selected"] and r["args_correct"] and r["answer_correct"] is not False)],
               "cost_usd": round(cost.cost_usd, 4), "minutes": round((time.monotonic() - t0) / 60, 1)}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "tool_use.json").write_text(json.dumps(summary, indent=1, default=str))
    PRIVATE.mkdir(parents=True, exist_ok=True)
    (PRIVATE / "tool_use_details.json").write_text(json.dumps(rows, indent=1, default=str, ensure_ascii=False))
    print(json.dumps({k: v for k, v in summary.items() if k != "failures"}, indent=1))
    return summary


if __name__ == "__main__":
    main()
