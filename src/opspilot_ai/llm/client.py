"""LiteLLM-backed implementation of :class:`LLMClient`.

Responsibilities layered here so agents stay provider-agnostic:

* resolve provider/model routing (via the provider registry);
* enforce a client-side rate limit (free-tier friendliness);
* retry transient failures with exponential backoff;
* normalize LiteLLM's response into :class:`LLMResponse`;
* track tokens and (theoretical) inference cost.
"""

from __future__ import annotations

from typing import Any

import litellm
from litellm.exceptions import (
    APIConnectionError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.llm.base import LLMClient, UsageTotals
from opspilot_ai.llm.provider import resolve_model
from opspilot_ai.llm.rate_limiter import RateLimiter
from opspilot_ai.logging import get_logger
from opspilot_ai.schemas.llm import LLMResponse, Message, TokenUsage, ToolCall

logger = get_logger(__name__)

# Only transient, retryable conditions. Auth/validation errors fail fast.
RETRYABLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    Timeout,
    RateLimitError,
    APIConnectionError,
    InternalServerError,
    ServiceUnavailableError,
)


class LiteLLMClient(LLMClient):
    """Concrete client that routes completions through LiteLLM."""

    def __init__(self, settings: LLMSettings, *, rate_limiter: RateLimiter | None = None) -> None:
        self._settings = settings
        self._model = resolve_model(settings.provider, settings.model)
        self._api_key = settings.api_key.get_secret_value() if settings.api_key else None
        self._rate_limiter = rate_limiter or RateLimiter(settings.requests_per_minute)
        self._usage = UsageTotals()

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
        params = self._build_params(messages, temperature, max_tokens, tools, response_format)
        await self._rate_limiter.acquire()
        raw = await self._call_with_retry(params)
        response = self._parse(raw)
        self._usage.record(response)
        logger.debug(
            "llm.complete",
            model=self._model,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            cost_usd=response.cost_usd,
            finish_reason=response.finish_reason,
        )
        return response

    def _build_params(
        self,
        messages: list[Message],
        temperature: float | None,
        max_tokens: int | None,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self._model,
            "messages": [m.to_wire() for m in messages],
            "temperature": temperature if temperature is not None else self._settings.temperature,
            "timeout": self._settings.timeout_seconds,
        }
        resolved_max = max_tokens if max_tokens is not None else self._settings.max_tokens
        if resolved_max is not None:
            params["max_tokens"] = resolved_max
        if self._api_key is not None:
            params["api_key"] = self._api_key
        if tools:
            params["tools"] = tools
        if response_format is not None:
            params["response_format"] = response_format
        return params

    async def _call_with_retry(self, params: dict[str, Any]) -> Any:
        retryer: AsyncRetrying = AsyncRetrying(
            stop=stop_after_attempt(self._settings.max_retries + 1),
            wait=wait_exponential(
                multiplier=self._settings.retry_base_delay,
                max=self._settings.retry_max_delay,
            ),
            retry=retry_if_exception_type(RETRYABLE_EXCEPTIONS),
            reraise=True,
        )
        async for attempt in retryer:
            with attempt:
                return await litellm.acompletion(**params)
        raise RuntimeError("unreachable: AsyncRetrying exhausted without return or raise")

    def _parse(self, raw: Any) -> LLMResponse:
        choice = raw.choices[0]
        message = choice.message
        content = message.content or ""

        tool_calls: list[ToolCall] = []
        for call in getattr(message, "tool_calls", None) or []:
            tool_calls.append(
                ToolCall(
                    id=call.id,
                    name=call.function.name,
                    arguments=call.function.arguments or "{}",
                )
            )

        usage = self._parse_usage(getattr(raw, "usage", None))
        return LLMResponse(
            content=content,
            model=getattr(raw, "model", self._model),
            finish_reason=getattr(choice, "finish_reason", None),
            usage=usage,
            cost_usd=self._safe_cost(raw),
            tool_calls=tool_calls,
        )

    @staticmethod
    def _parse_usage(usage: Any) -> TokenUsage:
        if usage is None:
            return TokenUsage()
        return TokenUsage(
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(usage, "total_tokens", 0) or 0,
        )

    @staticmethod
    def _safe_cost(raw: Any) -> float:
        """Theoretical cost in USD; 0.0 when LiteLLM has no pricing (e.g. free tier)."""
        try:
            cost = litellm.completion_cost(completion_response=raw)
            return float(cost) if cost else 0.0
        except Exception:  # cost is best-effort; pricing gaps must never be fatal
            return 0.0
