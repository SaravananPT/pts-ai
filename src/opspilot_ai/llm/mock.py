"""Offline mock LLM client for deterministic unit tests and local runs.

Never makes a network call. Returns scripted responses so the full agent stack
can be exercised in CI without API keys, quotas, or cost. Selected whenever the
configured provider is ``mock``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from opspilot_ai.llm.base import LLMClient, UsageTotals
from opspilot_ai.schemas.llm import LLMResponse, Message, TokenUsage

# A responder maps the inbound message list to a scripted response.
Responder = Callable[[list[Message]], LLMResponse]


class MockLLMClient(LLMClient):
    """Return pre-programmed responses in order, or via a responder callable."""

    def __init__(
        self,
        responses: Sequence[LLMResponse | str] | None = None,
        *,
        responder: Responder | None = None,
        model: str = "mock/mock-1",
    ) -> None:
        if responses is not None and responder is not None:
            raise ValueError("Provide either `responses` or `responder`, not both.")
        self._queue: list[LLMResponse] = [self._coerce(r, model) for r in (responses or [])]
        self._responder = responder
        self._model = model
        self._usage = UsageTotals()
        self.calls: list[list[Message]] = []
        """Record of every message list received, for test assertions."""

    @property
    def model(self) -> str:
        return self._model

    @property
    def usage_total(self) -> UsageTotals:
        return self._usage

    async def complete(
        self,
        messages: list[Message],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        if self._responder is not None:
            response = self._responder(messages)
        elif self._queue:
            response = self._queue.pop(0)
        else:
            raise RuntimeError("MockLLMClient exhausted: no scripted response available.")
        self._usage.record(response)
        return response

    def _coerce(self, item: LLMResponse | str, model: str) -> LLMResponse:
        if isinstance(item, LLMResponse):
            return item
        return LLMResponse(
            content=item,
            model=model,
            finish_reason="stop",
            usage=TokenUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            cost_usd=0.0,
        )
