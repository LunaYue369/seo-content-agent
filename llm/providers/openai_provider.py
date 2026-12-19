"""OpenAI adapter for the LLMClient interface."""

from __future__ import annotations

import logging

from openai import OpenAI

import config as cfg
from llm.base import LLMClient

log = logging.getLogger(__name__)


class OpenAIClient(LLMClient):

    """Client for GPT models."""
    def __init__(self, task, model, merchant_id, merchant_cfg):
        super().__init__(task, model, merchant_id, provider="openai",
                         merchant_cfg=merchant_cfg)
        if not cfg.OPENAI_API_KEY:
            raise RuntimeError(
                f"Task {task} is routed to the OpenAI model {model}, but OPENAI_API_KEY is not set"
            )
        self._client = OpenAI(api_key=cfg.OPENAI_API_KEY)

    def _raw_complete(self, *, system, user, max_tokens, temperature,
                      json_mode, thinking):
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        return self._raw_complete_messages(
            messages=messages, max_tokens=max_tokens, temperature=temperature,
            json_mode=json_mode, thinking=thinking,
        )

    def _raw_complete_messages(self, *, messages, max_tokens, temperature,
                               json_mode, thinking):
        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        resp = self._client.chat.completions.create(**kwargs)

        text = resp.choices[0].message.content or ""
        pt = resp.usage.prompt_tokens
        ct = resp.usage.completion_tokens
        return text, pt, ct
