"""Brief pipeline as a LangGraph graph: monitor -> tools -> ... -> writer -> verifier.

    monitor <-> tools        tool-calling loop (guards: 12 calls, repeated-call stop, turn cap)
    writer -> verify         draft cites evidence ids; verify checks it
    verify -> writer         with the list of failures, at most MAX_REVISIONS times
    verify -> publish | blocked

The verifier checks extracted claims against cited evidence. Every LLM response is
counted against the run's cost cap.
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

from ..verify.verifier import verify_draft
from . import prompts
from .ledger import CostCapExceeded, GuardStop, RunGuard
from .llm import ModelCallFailed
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
    claims: list[dict]
    revisions: int
    history: list[dict]                       # every draft and its failures
    status: str
    stop_reason: str


def _text(msg) -> str:
    t = getattr(msg, "text", None)      # property in langchain-core 1.x (str subclass)
    return str(t) if isinstance(t, str) else str(msg.content)


def _cache_last_block(message):
    """Copy a message and attach a Claude breakpoint to its final content block."""
    blocks = message.content if isinstance(message.content, list) else [message.content]
    last = blocks[-1]
    if isinstance(last, str):
        last = {"type": "text", "text": last}
    return message.model_copy(update={"content": [
        *blocks[:-1], {**last, "cache_control": {"type": "ephemeral"}},
    ]})


def build_graph(model, toolbox: Toolbox, guard: RunGuard, as_of: date, prev: date, *,
                prompt_caching: bool = False, verifier_model=None, verifier_pricing=None):
    """verifier_model (priced by verifier_pricing, an LLMConfig) does claim extraction and
    causal judgment; by default the writer's model does. Both spend the one run budget."""
    monitor_llm = model.bind_tools(tool_schemas())
    ledger = toolbox.ledger

    def invoke(llm, messages, stage, pricing=None):
        guard.before_llm()
        try:
            response = llm.invoke(messages)
        except Exception as error:
            reason = f"{stage} model request failed ({type(error).__name__})"
            guard.events.append(reason)
            raise ModelCallFailed(reason) from error
        guard.add_usage(response, stage, pricing)
        return response

    def monitor(state: BriefState):
        messages = state["messages"]
        if prompt_caching:
            messages = [*messages[:-1], _cache_last_block(messages[-1])]
        try:
            resp = invoke(monitor_llm, messages, "monitor")
        except (CostCapExceeded, ModelCallFailed) as e:
            return {"stop_reason": str(e)}
        return {"messages": [resp], "monitor_turns": state.get("monitor_turns", 0) + 1}

    def after_monitor(state: BriefState):
        if state.get("stop_reason"):
            return "stop"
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
        if prompt_caching:
            msgs[-1] = _cache_last_block(msgs[-1])
        revising = bool(state.get("failures"))
        if revising:
            msgs.append(HumanMessage(prompts.REVISION_TASK.format(
                failures=json.dumps(state["failures"], indent=1), draft=state["draft"])))
        try:
            resp = invoke(model, msgs, "revision" if revising else "writer")
        except (CostCapExceeded, ModelCallFailed) as e:
            return {"stop_reason": str(e)}
        return {"draft": _text(resp).strip(), "notes": notes,
                "revisions": state.get("revisions", 0) + (1 if revising else 0)}

    def verify(state: BriefState):
        findings, reason = verify_draft(state["draft"], ledger,
                                        lambda stage, msgs: invoke(verifier_model or model, msgs, stage,
                                                                   verifier_pricing if verifier_model else None))
        claims = [finding.report() for finding in findings]
        failures = [finding.failure() for finding in findings if finding.status != "verified"]
        hist = state.get("history", []) + [{"draft": state["draft"], "claims": claims, "failures": failures}]
        return {"claims": claims, "failures": failures, "history": hist, "stop_reason": reason}

    def after_verify(state: BriefState):
        if state.get("stop_reason"):
            return "stop"
        if not state["failures"]:
            return "publish"
        return "writer" if state.get("revisions", 0) < MAX_REVISIONS else "blocked"

    def stop(state: BriefState):
        return {"status": "blocked" if "draft" in state else f"aborted: {state['stop_reason']}"}

    g = StateGraph(BriefState)
    g.add_node("monitor", monitor)
    g.add_node("tools", tools)
    g.add_node("writer", writer)
    g.add_node("verify", verify)
    g.add_node("publish", lambda s: {"status": "published"})
    g.add_node("blocked", lambda s: {"status": "blocked"})
    g.add_node("stop", stop)
    g.add_edge(START, "monitor")
    g.add_conditional_edges("monitor", after_monitor, ["tools", "writer", "stop"])
    g.add_conditional_edges("tools", after_tools, ["monitor", "writer"])
    g.add_conditional_edges("writer", lambda s: "stop" if s.get("stop_reason") else "verify",
                            ["verify", "stop"])
    g.add_conditional_edges("verify", after_verify, ["publish", "writer", "blocked", "stop"])
    g.add_edge("publish", END)
    g.add_edge("blocked", END)
    g.add_edge("stop", END)
    return g.compile()


def run_config(trace: dict | None = None) -> dict:
    """LangGraph config: the recursion limit, plus a run name, tags and metadata that LangSmith
    records on the trace when tracing is on (they are ignored otherwise)."""
    trace = trace or {}
    tags = ["fimon", "daily-brief"] + ([f"as_of:{trace['as_of']}"] if trace.get("as_of") else [])
    return {"recursion_limit": RECURSION_LIMIT, "run_name": "daily-brief", "tags": tags, "metadata": dict(trace)}


def generate_brief(model, toolbox: Toolbox, guard: RunGuard, as_of: date, prev: date, *,
                   prompt_caching: bool = False, verifier_model=None, verifier_pricing=None,
                   trace: dict | None = None) -> dict:
    """Run the graph. Never raises for guard or recursion stops: the result's status says
    what happened (published, blocked, aborted: ...). `trace` is attached to the LangSmith trace
    as metadata (run id, dates, models), so traces can be matched to brief_run.json."""
    graph = build_graph(model, toolbox, guard, as_of, prev, prompt_caching=prompt_caching,
                        verifier_model=verifier_model, verifier_pricing=verifier_pricing)
    init = {"messages": [SystemMessage(prompts.MONITOR_SYSTEM),
                         HumanMessage(prompts.MONITOR_TASK.format(as_of=as_of, prev=prev))]}
    t0 = time.monotonic()
    final, status = {}, None
    try:
        final = graph.invoke(init, config=run_config(trace))
        status = final.get("status")
    except GraphRecursionError:
        status = f"aborted: recursion limit ({RECURSION_LIMIT}) reached"
        guard.events.append(status)
    finally:
        toolbox.close()
    return {"status": status, "stop_reason": final.get("stop_reason"), "draft": final.get("draft"),
            "failures": final.get("failures", []), "claims": final.get("claims", []),
            "revisions": final.get("revisions", 0), "history": final.get("history", []),
            "monitor_notes": final.get("notes"), "monitor_turns": final.get("monitor_turns"),
            "latency_s": round(time.monotonic() - t0, 2), "tool_errors": toolbox.errors,
            "guard": guard.report(), "n_evidence": len(toolbox.ledger.entries)}
