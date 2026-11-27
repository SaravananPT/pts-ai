"""Abstract LLM client interface and cumulative usage accounting."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel

from opspilot_ai.schemas.llm import LLMResponse, Message, TokenUsage


class UsageTotals(BaseModel):
    """Running totals for a client instance, used by benchmarking."""

    calls: int = 0
    usage: TokenUsage = TokenUsage()
    cost_usd: float = 0.0

    def record(self, response: LLMResponse) -> None:
        self.calls += 1
        self.usage = self.usage + response.usage
        self.cost_usd += response.cost_usd


class LLMClient(ABC):
    """Provider-independent async LLM interface.

    Implementations must normalize every provider's wire format into the shared
    :class:`~opspilot_ai.schemas.llm.LLMResponse` contract and keep a running
    :class:`UsageTotals` so callers can measure token and cost consumption.
    """

    @property
    @abstractmethod
    def model(self) -> str:
        """Fully-qualified model identifier in use."""

    @property
    @abstractmethod
    def usage_total(self) -> UsageTotals:
        """Cumulative token/cost usage for this client instance."""

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Run a single completion and return a normalized response."""
