"""Chat model and run configuration from the environment (.env).

LLM_MODEL                 provider:model: "bedrock:global.anthropic.claude-opus-4-6-v1",
                          "anthropic:<model>" or "openai:<model>"
LLM_PRICE_IN_PER_MTOK     USD per million input tokens for that model   (required: cost cap)
LLM_PRICE_OUT_PER_MTOK    USD per million output tokens                 (required: cost cap)
LLM_CACHE_READ_MULTIPLIER  price of cached reads relative to ordinary input (Claude default 0.10)
LLM_CACHE_WRITE_MULTIPLIER price of 5-minute writes relative to ordinary input (Claude default 1.25)
LLM_TIMEOUT_S             per-request timeout (default 60)
LLM_TEMPERATURE           default 0; "none" for models that reject a temperature
LLM_COST_CAP_USD          per-run cap (default 0.25), shared by every model in the run

VERIFIER_LLM_MODEL        optional second model for claim extraction and causal judgment, e.g.
                          "bedrock:global.anthropic.claude-sonnet-4-6"; unset = LLM_MODEL does both.
                          Needs its own VERIFIER_LLM_PRICE_IN_PER_MTOK / _OUT_PER_MTOK and accepts
                          VERIFIER_LLM_CACHE_*_MULTIPLIER and VERIFIER_LLM_TIMEOUT_S (default LLM_TIMEOUT_S).

Bedrock: AWS_BEARER_TOKEN_BEDROCK or BEDROCK_API_KEY (a Bedrock API key) and AWS_REGION. Claude models
numbered 4.6 or lower reject API version 2026-10-21 on Bedrock, which anthropic>=2
sends, so requirements.txt pins anthropic<2 (it sends bedrock-2023-05-31).
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

from .ledger import COST_CAP_USD


# Claim extraction on a long draft used 3,285 output tokens live; 4,096 left too little room.
# Only tokens actually produced are billed.
MAX_OUTPUT_TOKENS = 8192


class ConfigError(SystemExit):
    pass


class ModelCallFailed(Exception):
    """A provider request failed before a usable response was returned."""


@dataclass(frozen=True)
class LLMConfig:
    model: str
    price_in_per_mtok: float
    price_out_per_mtok: float
    timeout_s: float = 60.0
    temperature: float | None = 0.0
    cost_cap_usd: float = COST_CAP_USD
    cache_read_multiplier: float = 1.0
    cache_write_multiplier: float = 1.0

    @property
    def prompt_caching(self) -> bool:
        return self.model.partition(":")[0] in {"anthropic", "bedrock"}

    @classmethod
    def from_env(cls, prefix: str = "LLM_") -> "LLMConfig":
        """Read {prefix}MODEL, prices and cache multipliers. Temperature and the run's cost
        cap always come from LLM_*; the timeout from {prefix}TIMEOUT_S, else LLM_TIMEOUT_S."""
        from ..data import sources  # noqa: F401  (loads .env)
        env = os.environ
        model = env.get(f"{prefix}MODEL", "").strip()
        if ":" not in model:
            raise ConfigError(f"Set {prefix}MODEL in .env as provider:model, e.g. "
                              "bedrock:global.anthropic.claude-opus-4-6-v1")
        try:
            pin = float(env[f"{prefix}PRICE_IN_PER_MTOK"])
            pout = float(env[f"{prefix}PRICE_OUT_PER_MTOK"])
        except (KeyError, ValueError):
            raise ConfigError(f"Set {prefix}PRICE_IN_PER_MTOK and {prefix}PRICE_OUT_PER_MTOK in .env (USD per "
                              "million tokens, from the provider's price list): the per-run cost cap needs them")
        t = env.get("LLM_TEMPERATURE", "0").strip().lower()
        claude = model.partition(":")[0] in {"anthropic", "bedrock"}
        read = _multiplier(f"{prefix}CACHE_READ_MULTIPLIER", 0.1 if claude else 1.0)
        write = _multiplier(f"{prefix}CACHE_WRITE_MULTIPLIER", 1.25 if claude else 1.0)
        timeout = float(env.get(f"{prefix}TIMEOUT_S") or env.get("LLM_TIMEOUT_S") or 60)
        return cls(model, pin, pout, timeout,
                   None if t == "none" else float(t), float(env.get("LLM_COST_CAP_USD", COST_CAP_USD)),
                   read, write)

    @classmethod
    def verifier_from_env(cls) -> "LLMConfig | None":
        """The verifier's own model, or None when VERIFIER_LLM_MODEL is unset."""
        from ..data import sources  # noqa: F401  (loads .env)
        if not os.environ.get("VERIFIER_LLM_MODEL", "").strip():
            return None
        return cls.from_env("VERIFIER_LLM_")


def _multiplier(var: str, default: float) -> float:
    try:
        value = float(os.environ.get(var, default))
        if math.isfinite(value) and value >= 0:
            return value
    except ValueError:
        pass
    raise ConfigError(f"{var} must be a finite nonnegative number")


def make_chat_model(cfg: LLMConfig):
    provider, _, name = cfg.model.partition(":")
    kw = {"model": name, "timeout": cfg.timeout_s, "max_retries": 2}
    if cfg.temperature is not None:
        kw["temperature"] = cfg.temperature
    if provider == "openai":
        _need("OPENAI_API_KEY")
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(**kw)
    if provider == "anthropic":
        _need("ANTHROPIC_API_KEY")
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(max_tokens=MAX_OUTPUT_TOKENS, **kw)
    if provider == "bedrock":
        # Official Anthropic Bedrock client (bedrock-runtime), driven by ChatAnthropic.
        # The client reads the Bedrock API key from AWS_BEARER_TOKEN_BEDROCK; timeout and
        # retries are configured on the client because ChatAnthropic ignores its own then.
        token = os.environ.get("AWS_BEARER_TOKEN_BEDROCK") or os.environ.get("BEDROCK_API_KEY")
        if not token:
            raise ConfigError("Set AWS_BEARER_TOKEN_BEDROCK (or BEDROCK_API_KEY) in .env: a Bedrock API key")
        _need("AWS_REGION")
        from anthropic import AnthropicBedrock
        from langchain_anthropic import ChatAnthropic
        client = AnthropicBedrock(api_key=token, aws_region=os.environ["AWS_REGION"],
                                  timeout=cfg.timeout_s, max_retries=2)
        extra = {"temperature": cfg.temperature} if cfg.temperature is not None else {}
        return ChatAnthropic(model=name, client=client, max_tokens=MAX_OUTPUT_TOKENS, **extra)
    raise ConfigError(f"Unsupported LLM provider {provider!r}: use bedrock, anthropic or openai")


def _need(var: str):
    if not os.environ.get(var):
        raise ConfigError(f"{var} is not set (.env)")


def configure_tracing():
    """LangSmith tracing only when a key is configured; otherwise make sure it's off
    so an empty key doesn't produce failed uploads."""
    if not os.environ.get("LANGSMITH_API_KEY"):
        os.environ["LANGSMITH_TRACING"] = "false"
