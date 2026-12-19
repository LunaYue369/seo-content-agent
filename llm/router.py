"""Picks the model by task and the provider by model name. The single entry point for every LLM call."""

from __future__ import annotations

import logging

import config as cfg
from llm.base import LLMClient
from llm.providers.openai_provider import OpenAIClient
from llm.providers.anthropic_provider import AnthropicClient

log = logging.getLogger(__name__)


def _resolve_model(task: str, merchant_cfg: dict) -> str:
    routing = (merchant_cfg or {}).get("routing") or {}
    model = routing.get(task) or cfg.DEFAULT_ROUTING.get(task)
    if not model:
        raise ValueError(
            f"Unknown task '{task}': it is in neither merchant.json routing nor config.DEFAULT_ROUTING. "
            f"Known tasks: {sorted(cfg.DEFAULT_ROUTING)}"
        )
    return model


def _pick_provider(model: str) -> str:
    name = model.lower()
    if name.startswith("claude"):
        return "anthropic"
    if name.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    log.warning("cannot tell the provider from the model name %s, using openai", model)
    return "openai"


_PROVIDERS: dict[str, type[LLMClient]] = {
    "openai": OpenAIClient,
    "anthropic": AnthropicClient,
}


def route(task: str, merchant_cfg: dict) -> LLMClient:
    """Return a configured client for a task: merchant routing first, then the global default."""
    model = _resolve_model(task, merchant_cfg)
    provider = _pick_provider(model)
    merchant_id = (merchant_cfg or {}).get("merchant_id", "unknown")

    client_cls = _PROVIDERS[provider]
    return client_cls(
        task=task,
        model=model,
        merchant_id=merchant_id,
        merchant_cfg=merchant_cfg,
    )
