"""Brief pipeline as a LangGraph graph: monitor -> tools -> ... -> writer -> verifier.

    monitor <-> tools        tool-calling loop (guards: 12 calls, repeated-call stop, turn cap)
    writer -> verify         draft cites evidence ids; verify checks it
    verify -> writer         with the list of failures, at most MAX_REVISIONS times
    verify -> publish | blocked

The verifier here is the Phase 3 citation check (fimon/agents/citecheck.py); Phase 4
replaces it. Every LLM response is counted against the run's cost cap.
"""
from __future__ import annotations

import json
import time
from datetime import date
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from . import prompts
from .citecheck import check_citations
from .ledger import CostCapExceeded, EvidenceLedger, GuardStop, RunGuard
from .tools import Toolbox, tool_schemas

RECURSION_LIMIT = 25
MAX_REVISIONS = 2
# Keeps the worst case inside RECURSION_LIMIT: 7 monitor + 6 tools steps,
# 3 x (writer + verify), 1 publish = 20 steps.
MAX_MONITOR_TURNS = 7


class BriefState(TypedDict, total=False):
    messages: Annotated[list, add_messages]   # monitor conversation
    monitor_turns: int
    monitor_stop: str | None
    notes: str
    draft: str
    failures: list[dict]
    revisions: int
    history: list[dict]                       # every draft and its failures
    status: str


def _text(msg) -> str:
    t = getattr(msg, "text", None)      # property in langchain-core 1.x (str subclass)
    return str(t) if isinstance(t, str) else str(msg.content)


def build_graph(model, toolbox: Toolbox, guard: RunGuard, as_of: date, prev: date):
    monitor_llm = model.bind_tools(tool_schemas())
    ledger = toolbox.ledger

    def monitor(state: BriefState):
        resp = monitor_llm.invoke(state["messages"])
        guard.add_usage(resp)
        return {"messages": [resp], "monitor_turns": state.get("monitor_turns", 0) + 1}

    def after_monitor(state: BriefState):
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None) and state["monitor_turns"] < MAX_MONITOR_TURNS:
            return "tools"
        if getattr(last, "tool_calls", None):
            guard.events.append(f"monitor stopped: turn cap ({MAX_MONITOR_TURNS})")
        return "writer"

    def tools(state: BriefState):
        out, stop = [], None
        for tc in state["messages"][-1].tool_calls:
            if stop:
                res = {"error": f"not run: monitor stopped ({stop})"}
            else:
                try:
                    res = toolbox.call(tc["name"], tc.get("args") or {})
                except GuardStop as e:
                    stop = str(e)
                    res = {"error": f"not run: {stop}"}
            out.append(ToolMessage(content=json.dumps(res, default=str), tool_call_id=tc["id"], name=tc["name"]))
        return {"messages": out, "monitor_stop": stop}

    def after_tools(state: BriefState):
        return "writer" if state.get("monitor_stop") else "monitor"

    def writer(state: BriefState):
        notes = next((_text(m) for m in reversed(state["messages"])
                      if isinstance(m, AIMessage) and not m.tool_calls and _text(m).strip()), "(none)")
        task = prompts.WRITER_TASK.format(as_of=as_of, prev=prev, notes=notes, evidence=ledger.for_prompt())
        msgs = [SystemMessage(prompts.WRITER_SYSTEM), HumanMessage(task)]
        revising = bool(state.get("failures"))
        if revising:
            msgs.append(HumanMessage(prompts.REVISION_TASK.format(
                failures=json.dumps(state["failures"], indent=1), draft=state["draft"])))
        resp = model.invoke(msgs)
        guard.add_usage(resp)
        return {"draft": _text(resp).strip(), "notes": notes,
                "revisions": state.get("revisions", 0) + (1 if revising else 0)}

    def verify(state: BriefState):
        failures = check_citations(state["draft"], ledger)
        hist = state.get("history", []) + [{"draft": state["draft"], "failures": failures}]
        return {"failures": failures, "history": hist}

    def after_verify(state: BriefState):
        if not state["failures"]:
            return "publish"
        return "writer" if state.get("revisions", 0) < MAX_REVISIONS else "blocked"

    g = StateGraph(BriefState)
    g.add_node("monitor", monitor)
    g.add_node("tools", tools)
    g.add_node("writer", writer)
    g.add_node("verify", verify)
    g.add_node("publish", lambda s: {"status": "published"})
    g.add_node("blocked", lambda s: {"status": "blocked"})
    g.add_edge(START, "monitor")
    g.add_conditional_edges("monitor", after_monitor, ["tools", "writer"])
    g.add_conditional_edges("tools", after_tools, ["monitor", "writer"])
    g.add_edge("writer", "verify")
    g.add_conditional_edges("verify", after_verify, ["publish", "writer", "blocked"])
    g.add_edge("publish", END)
    g.add_edge("blocked", END)
    return g.compile()


def generate_brief(model, toolbox: Toolbox, guard: RunGuard, as_of: date, prev: date) -> dict:
    """Run the graph. Never raises for guard or recursion stops: the result's status says
    what happened (published, blocked, aborted: ...)."""
    graph = build_graph(model, toolbox, guard, as_of, prev)
    init = {"messages": [SystemMessage(prompts.MONITOR_SYSTEM),
                         HumanMessage(prompts.MONITOR_TASK.format(as_of=as_of, prev=prev))]}
    t0 = time.monotonic()
    final, status = {}, None
    try:
        final = graph.invoke(init, config={"recursion_limit": RECURSION_LIMIT})
        status = final.get("status")
    except CostCapExceeded as e:
        status = f"aborted: {e}"
    except GraphRecursionError:
        status = f"aborted: recursion limit ({RECURSION_LIMIT}) reached"
        guard.events.append(status)
    finally:
        toolbox.close()
    return {"status": status, "draft": final.get("draft"), "failures": final.get("failures", []),
            "revisions": final.get("revisions", 0), "history": final.get("history", []),
            "monitor_notes": final.get("notes"), "monitor_turns": final.get("monitor_turns"),
            "latency_s": round(time.monotonic() - t0, 2), "tool_errors": toolbox.errors,
            "guard": guard.report(), "n_evidence": len(toolbox.ledger.entries)}
