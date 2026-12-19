"""One interface over LLM vendors: every agent calls LLMClient.complete() and never a vendor SDK."""

from __future__ import annotations

import abc
import logging
from dataclasses import dataclass
from typing import Any

from services import usage_tracker
from llm import cost

log = logging.getLogger(__name__)


@dataclass
class LLMResult:
    """The vendor-neutral result of one completion."""
    text: str
    prompt_tokens: int
    completion_tokens: int
    model: str
    provider: str
    task: str
    cost: float = 0.0
    raw: Any = None


class LLMClient(abc.ABC):

    """Base class of all provider clients: budget check, the vendor call, usage accounting."""
    def __init__(self, task: str, model: str, merchant_id: str,
                 provider: str, merchant_cfg: dict) -> None:
        self.task = task
        self.model = model
        self.merchant_id = merchant_id
        self.provider = provider
        self.merchant_cfg = merchant_cfg

    def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 4000,
        temperature: float = 0.7,
        json_mode: bool = False,
        thinking: bool = False,
        label: str = "",
    ) -> LLMResult:
        cost.check_budget(self.merchant_cfg, about_to_call=f"{self.task}:{self.model}")

        text, pt, ct = self._raw_complete(
            system=system,
            user=user,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            thinking=thinking,
        )

        return self._finish(text, pt, ct, label=label)

    def complete_messages(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 4000,
        temperature: float = 0.7,
        json_mode: bool = False,
        thinking: bool = False,
        label: str = "",
    ) -> LLMResult:
        cost.check_budget(self.merchant_cfg, about_to_call=f"{self.task}:{self.model}")
        text, pt, ct = self._raw_complete_messages(
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            thinking=thinking,
        )
        return self._finish(text, pt, ct, label=label)

    def _finish(self, text: str, pt: int, ct: int, *, label: str) -> LLMResult:
        rec = usage_tracker.record_usage(
            merchant_id=self.merchant_id,
            agent=label or self.task,
            model=self.model,
            prompt_tokens=pt,
            completion_tokens=ct,
        )
        log.info("[%s] llm task=%s model=%s pt=%d ct=%d cost=$%.4f",
                 self.merchant_id, self.task, self.model, pt, ct, rec.get("cost", 0.0))
        return LLMResult(
            text=text,
            prompt_tokens=pt,
            completion_tokens=ct,
            model=self.model,
            provider=self.provider,
            task=self.task,
            cost=rec.get("cost", 0.0),
        )

    @abc.abstractmethod
    def _raw_complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
        json_mode: bool,
        thinking: bool,
    ) -> tuple[str, int, int]:
        raise NotImplementedError

    @abc.abstractmethod
    def _raw_complete_messages(
        self,
        *,
        messages: list[dict],
        max_tokens: int,
        temperature: float,
        json_mode: bool,
        thinking: bool,
    ) -> tuple[str, int, int]:
        raise NotImplementedError
