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
MAX_CALC_CALLS = 4          # calc has its own budget: it reads the ledger, not the engine
COST_CAP_USD = 0.25
CALC = "calc"


class GuardStop(Exception):
    """Stops the monitor's tool loop; the run continues to the writer with the
    evidence gathered so far."""


class CalcBudgetReached(Exception):
    """No calc calls left; the monitor may still call data tools."""


class CostCapExceeded(Exception):
    """The run has no budget to start another LLM call."""


def canonical_args(args: dict) -> str:
    return json.dumps(args or {}, sort_keys=True, separators=(",", ":"), default=str)


@dataclass
class EvidenceLedger:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    entries: list[dict] = field(default_factory=list)

    def record(self, tool: str, args: dict, output: dict, provenance: dict | None = None) -> str:
        """provenance: {"source", "as_of"}, kept beside the output (the verifier reads only output)."""
        eid = f"E{len(self.entries) + 1}"
        self.entries.append({"id": eid, "run_id": self.run_id, "tool": tool, "args": args or {},
                             "output": output, **(provenance or {}),
                             "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        return eid

    def get(self, eid: str) -> dict | None:
        return next((e for e in self.entries if e["id"] == eid), None)

    def for_prompt(self) -> str:
        """Entries as the writer sees them (no run id or timestamp)."""
        keys = ("id", "tool", "args", "source", "as_of", "output")
        return json.dumps([{k: e[k] for k in keys if k in e} for e in self.entries],
                          separators=(",", ":"), default=str)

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
    max_calc_calls: int = MAX_CALC_CALLS
    cost_cap_usd: float = COST_CAP_USD
    cache_read_multiplier: float = 1.0
    cache_write_multiplier: float = 1.0
    n_tool_calls: int = 0
    n_calc_calls: int = 0
    n_llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    usage_estimated: bool = False
    events: list[str] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    _seen: set = field(default_factory=set)

    spent_usd: float = 0.0

    @property
    def cost_usd(self) -> float:
        return self.spent_usd

    @staticmethod
    def call_cost(pricing, tokens_in: int, tokens_out: int, cache_read: int, cache_creation: int) -> float:
        """USD for one response; tokens_in includes cache reads and writes (LangChain's total)."""
        uncached = tokens_in - cache_read - cache_creation
        priced_input = uncached + cache_read * pricing.cache_read_multiplier
        priced_input += cache_creation * pricing.cache_write_multiplier
        return (priced_input * pricing.price_in_per_mtok + tokens_out * pricing.price_out_per_mtok) / 1e6

    def before_tool(self, name: str, args: dict) -> None:
        key = (name, canonical_args(args))
        if key in self._seen:
            self._stop(f"repeated call: {name}({canonical_args(args)}) was already called")
        if name == CALC:
            if self.n_calc_calls >= self.max_calc_calls:
                self.events.append(f"calc budget reached ({self.max_calc_calls})")
                raise CalcBudgetReached(f"calc budget reached ({self.max_calc_calls} calls)")
            self._seen.add(key)
            self.n_calc_calls += 1
            return
        if self.n_tool_calls >= self.max_tool_calls:
            self._stop(f"tool-call budget reached ({self.max_tool_calls})")
        self._seen.add(key)
        self.n_tool_calls += 1

    def _stop(self, reason: str):
        self.events.append(f"monitor stopped: {reason}")
        raise GuardStop(reason)

    def before_llm(self) -> None:
        """Check recorded spend before calling. The last paid call can overshoot."""
        if self.cost_usd >= self.cost_cap_usd:
            msg = f"cost cap reached: ${self.cost_usd:.4f} spent (cap ${self.cost_cap_usd:.2f})"
            self.events.append(msg)
            raise CostCapExceeded(msg)

    def add_usage(self, message, stage: str = "", pricing=None) -> None:
        """Record a completed response, including usage reported for cached input.
        pricing (an LLMConfig) prices a call to a different model; default: this guard's prices."""
        u = getattr(message, "usage_metadata", None)
        details = (u or {}).get("input_token_details") or {}
        tokens_in = 0
        if u:
            tokens_in = int(u.get("input_tokens", 0))
            tokens_out = int(u.get("output_tokens", 0))
        else:
            self.usage_estimated = True
            tokens_out = len(str(getattr(message, "content", ""))) // 3 + 1
        cache_read = int(details.get("cache_read") or 0)
        # LangChain clears the aggregate when Anthropic reports per-TTL write counts.
        cache_creation = int(details.get("cache_creation") or (
            (details.get("ephemeral_5m_input_tokens") or 0) + (details.get("ephemeral_1h_input_tokens") or 0)
        ))
        self.n_llm_calls += 1
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.cache_read += cache_read
        self.cache_creation += cache_creation
        cost = self.call_cost(pricing or self, tokens_in, tokens_out, cache_read, cache_creation)
        self.spent_usd += cost
        call = {"stage": stage, "tokens_in": tokens_in, "tokens_out": tokens_out,
                "cache_read": cache_read, "cache_creation": cache_creation, "cost_usd": round(cost, 6)}
        if model := getattr(pricing, "model", None):
            call["model"] = model
        self.llm_calls.append(call)

    def report(self) -> dict:
        return {"n_tool_calls": self.n_tool_calls, "n_calc_calls": self.n_calc_calls, "n_llm_calls": self.n_llm_calls,
                "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "cache_read": self.cache_read, "cache_creation": self.cache_creation,
                "llm_calls": self.llm_calls,
                "cost_usd": round(self.cost_usd, 6), "usage_estimated": self.usage_estimated,
                "cost_cap_usd": self.cost_cap_usd, "max_tool_calls": self.max_tool_calls,
                "max_calc_calls": self.max_calc_calls,
                "events": self.events}
