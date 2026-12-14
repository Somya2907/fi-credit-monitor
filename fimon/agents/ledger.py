"""Evidence ledger and run guards.

Every successful tool call becomes one ledger entry (E1, E2, ...). The writer may
state a number only if it appears in a ledger entry it cites, and the verifier
checks claims against these entries. Guards bound what one run can do.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

MAX_TOOL_CALLS = 12
COST_CAP_USD = 0.25


class GuardStop(Exception):
    """Stops the monitor's tool loop; the run continues to the writer with the
    evidence gathered so far."""


class CostCapExceeded(Exception):
    """Aborts the run: no brief is published."""


def canonical_args(args: dict) -> str:
    return json.dumps(args or {}, sort_keys=True, separators=(",", ":"), default=str)


@dataclass
class EvidenceLedger:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    entries: list[dict] = field(default_factory=list)

    def record(self, tool: str, args: dict, output: dict) -> str:
        eid = f"E{len(self.entries) + 1}"
        self.entries.append({"id": eid, "run_id": self.run_id, "tool": tool, "args": args or {},
                             "output": output,
                             "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        return eid

    def get(self, eid: str) -> dict | None:
        return next((e for e in self.entries if e["id"] == eid), None)

    def for_prompt(self) -> str:
        """Entries as the writer sees them (no run id or timestamp)."""
        return json.dumps([{k: e[k] for k in ("id", "tool", "args", "output")} for e in self.entries],
                          indent=1, default=str)

    def save(self, path: Path) -> None:
        path.write_text("".join(json.dumps(e, default=str) + "\n" for e in self.entries))


@dataclass
class RunGuard:
    """Tool-call budget, repeated-call stop and cost cap for one run.

    Prices are USD per million tokens and come from configuration, never guessed:
    the cost cap cannot be enforced without them."""
    price_in_per_mtok: float
    price_out_per_mtok: float
    max_tool_calls: int = MAX_TOOL_CALLS
    cost_cap_usd: float = COST_CAP_USD
    n_tool_calls: int = 0
    n_llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    usage_estimated: bool = False
    events: list[str] = field(default_factory=list)
    _seen: set = field(default_factory=set)

    @property
    def cost_usd(self) -> float:
        return (self.tokens_in * self.price_in_per_mtok + self.tokens_out * self.price_out_per_mtok) / 1e6

    def before_tool(self, name: str, args: dict) -> None:
        key = (name, canonical_args(args))
        if key in self._seen:
            self._stop(f"repeated call: {name}({canonical_args(args)}) was already called")
        if self.n_tool_calls >= self.max_tool_calls:
            self._stop(f"tool-call budget reached ({self.max_tool_calls})")
        self._seen.add(key)
        self.n_tool_calls += 1

    def _stop(self, reason: str):
        self.events.append(f"monitor stopped: {reason}")
        raise GuardStop(reason)

    def add_usage(self, message) -> None:
        """Count one LLM response; raise CostCapExceeded once the run is over the cap.
        If the provider returns no usage, estimate it conservatively from text length
        (about 3 characters per token) and mark the run's usage as estimated."""
        self.n_llm_calls += 1
        u = getattr(message, "usage_metadata", None)
        if u:
            self.tokens_in += int(u.get("input_tokens", 0))
            self.tokens_out += int(u.get("output_tokens", 0))
        else:
            self.usage_estimated = True
            self.tokens_out += len(str(getattr(message, "content", ""))) // 3 + 1
        if self.cost_usd > self.cost_cap_usd:
            msg = f"cost cap exceeded: ${self.cost_usd:.4f} > ${self.cost_cap_usd:.2f}"
            self.events.append(msg)
            raise CostCapExceeded(msg)

    def report(self) -> dict:
        return {"n_tool_calls": self.n_tool_calls, "n_llm_calls": self.n_llm_calls,
                "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "cost_usd": round(self.cost_usd, 6), "usage_estimated": self.usage_estimated,
                "cost_cap_usd": self.cost_cap_usd, "max_tool_calls": self.max_tool_calls,
                "events": self.events}
