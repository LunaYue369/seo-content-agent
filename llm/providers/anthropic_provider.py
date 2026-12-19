"""Anthropic adapter for the LLMClient interface."""

from __future__ import annotations

import logging

import config as cfg
from llm.base import LLMClient

log = logging.getLogger(__name__)


class AnthropicClient(LLMClient):

    """Client for Claude models."""
    def __init__(self, task, model, merchant_id, merchant_cfg):
        super().__init__(task, model, merchant_id, provider="anthropic",
                         merchant_cfg=merchant_cfg)
        try:
            import anthropic
        except ModuleNotFoundError as e:
            raise RuntimeError(
                f"Task {task} is routed to the Anthropic model {model}, but the anthropic package is not installed. "
                f"Run `pip install anthropic`."
            ) from e
        if not cfg.ANTHROPIC_API_KEY:
            raise RuntimeError(
                f"Task {task} is routed to the Anthropic model {model}, but ANTHROPIC_API_KEY is not set. "
                f"To judge with a GPT model instead, set routing.judge in merchant.json to a gpt-* model."
            )
        self._client = anthropic.Anthropic(api_key=cfg.ANTHROPIC_API_KEY)

    def _raw_complete(self, *, system, user, max_tokens, temperature,
                      json_mode, thinking):
        return self._call(
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=max_tokens, thinking=thinking,
        )

    def _raw_complete_messages(self, *, messages, max_tokens, temperature,
                               json_mode, thinking):
        system_parts = []
        chat_messages = []
        seen_non_system = False
        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "system" and not seen_non_system:
                system_parts.append(content)
            elif role == "system":
                seen_non_system = True
                chat_messages.append({"role": "user", "content": f"[system] {content}"})
            else:
                seen_non_system = True
                chat_messages.append({"role": role, "content": content})

        if not chat_messages:
            chat_messages = [{"role": "user", "content": "Continue."}]

        return self._call(
            system="\n\n".join(p for p in system_parts if p),
            messages=chat_messages,
            max_tokens=max_tokens, thinking=thinking,
        )

    def _call(self, *, system, messages, max_tokens, thinking):
        thinking_cfg = {"type": "adaptive"} if thinking else {"type": "disabled"}

        resp = self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            thinking=thinking_cfg,
            messages=messages,
        )

        text = next((b.text for b in resp.content if b.type == "text"), "")
        pt = resp.usage.input_tokens
        ct = resp.usage.output_tokens
        return text, pt, ct
