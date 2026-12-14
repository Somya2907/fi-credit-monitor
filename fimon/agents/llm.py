"""Chat model and run configuration from the environment (.env).

LLM_MODEL                 provider:model, e.g. "openai:<model>" or "anthropic:<model>"
LLM_PRICE_IN_PER_MTOK     USD per million input tokens for that model   (required: cost cap)
LLM_PRICE_OUT_PER_MTOK    USD per million output tokens                 (required: cost cap)
LLM_TIMEOUT_S             per-request timeout (default 60)
LLM_TEMPERATURE           default 0; "none" for models that reject a temperature
LLM_COST_CAP_USD          per-run cap (default 0.25)
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .ledger import COST_CAP_USD


class ConfigError(SystemExit):
    pass


@dataclass(frozen=True)
class LLMConfig:
    model: str
    price_in_per_mtok: float
    price_out_per_mtok: float
    timeout_s: float = 60.0
    temperature: float | None = 0.0
    cost_cap_usd: float = COST_CAP_USD

    @classmethod
    def from_env(cls) -> "LLMConfig":
        from ..data import sources  # noqa: F401  (loads .env)
        env = os.environ
        model = env.get("LLM_MODEL", "").strip()
        if ":" not in model:
            raise ConfigError("Set LLM_MODEL in .env as provider:model, e.g. openai:<model> or anthropic:<model>")
        try:
            pin, pout = float(env["LLM_PRICE_IN_PER_MTOK"]), float(env["LLM_PRICE_OUT_PER_MTOK"])
        except (KeyError, ValueError):
            raise ConfigError("Set LLM_PRICE_IN_PER_MTOK and LLM_PRICE_OUT_PER_MTOK in .env (USD per million "
                              "tokens, from the provider's price list): the per-run cost cap needs them")
        t = env.get("LLM_TEMPERATURE", "0").strip().lower()
        return cls(model, pin, pout, float(env.get("LLM_TIMEOUT_S", 60)),
                   None if t == "none" else float(t), float(env.get("LLM_COST_CAP_USD", COST_CAP_USD)))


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
        return ChatAnthropic(max_tokens=4096, **kw)
    raise ConfigError(f"Unsupported LLM provider {provider!r}: use openai or anthropic")


def _need(var: str):
    if not os.environ.get(var):
        raise ConfigError(f"{var} is not set (.env)")


def configure_tracing():
    """LangSmith tracing only when a key is configured; otherwise make sure it's off
    so an empty key doesn't produce failed uploads."""
    if not os.environ.get("LANGSMITH_API_KEY"):
        os.environ["LANGSMITH_TRACING"] = "false"
