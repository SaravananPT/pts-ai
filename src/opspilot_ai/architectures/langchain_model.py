"""Build a provider-independent LangChain chat model from our settings, and a
single, shared invocation path for every LangChain-based architecture (V2-V4).

Only the LangChain-based architectures (V2+) import this, so the core LLM layer
stays free of LangChain. Provider/model still come from config — LangChain talks
to the provider through LiteLLM, exactly like our own client does.

``LLMInvoker`` centralizes the cross-cutting concerns (P1-8): client-side rate
limiting, a timeout, and retry that fires **only on transient failures**. V2, V3
and V4 all invoke through it, so a free-tier burst is throttled consistently and
an auth/validation error fails fast instead of being retried.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextvars import ContextVar
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool
from langchain_litellm import ChatLiteLLM
from litellm.exceptions import (
    APIConnectionError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
    wait_random_exponential,
)

from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.guardrails.redaction import redact
from opspilot_ai.llm.provider import get_provider_spec, resolve_model
from opspilot_ai.llm.quota_gate import QuotaGate
from opspilot_ai.llm.rate_limiter import RateLimiter

# Seconds spent waiting on the client-side rate limiter, accumulated per task
# context (an A2A agent sets a fresh cell per request), so latency attribution
# can separate quota waiting from model inference. Phase 15.
LLM_RATE_WAIT: ContextVar[list[float] | None] = ContextVar("llm_rate_wait", default=None)

# Only transient, retryable conditions. Auth/validation/bad-request errors must
# fail fast — retrying them wastes the rate-limit budget and hides real bugs.
TRANSIENT_EXCEPTIONS: tuple[type[BaseException], ...] = (
    Timeout,
    RateLimitError,
    APIConnectionError,
    InternalServerError,
    ServiceUnavailableError,
    asyncio.TimeoutError,
)


def _redacted(message: BaseMessage) -> BaseMessage:
    content = message.content
    if isinstance(content, str):
        clean: Any = redact(content)
    else:  # content blocks
        clean = [
            {**b, "text": redact(b["text"])}
            if isinstance(b, dict) and isinstance(b.get("text"), str)
            else redact(b)
            if isinstance(b, str)
            else b
            for b in content
        ]
    return message if clean == content else message.model_copy(update={"content": clean})


class LLMInvoker:
    """Shared invocation path: rate-limit -> timeout -> transient-only retry.

    Injected into V2/V3/V4. The default instance has rate limiting and timeout
    disabled so offline tests with fake models run without delay; the registry
    builds a configured instance from settings for live runs.
    """

    def __init__(
        self,
        *,
        rate_limiter: RateLimiter | None = None,
        max_retries: int = 3,
        timeout_s: float | None = None,
        retry_base_delay: float = 1.0,
        retry_max_delay: float = 20.0,
        quota_gate: QuotaGate | None = None,
    ) -> None:
        self._rate_limiter = rate_limiter or RateLimiter(0)
        self._max_retries = max_retries
        # Every request ATTEMPT sent to the provider (successes, failures and
        # retries), for exact live-budget accounting. Phase 15.
        self.attempts = 0
        self.failed_attempts = 0
        self._timeout_s = timeout_s
        self._retry_base_delay = retry_base_delay
        self._retry_max_delay = retry_max_delay
        self._quota_gate = quota_gate
        self._last_in_tokens = 0

    @classmethod
    def from_settings(cls, settings: LLMSettings) -> LLMInvoker:
        return cls(
            rate_limiter=RateLimiter(settings.requests_per_minute),
            max_retries=settings.max_retries,
            timeout_s=settings.timeout_seconds,
            retry_base_delay=settings.retry_base_delay,
            retry_max_delay=settings.retry_max_delay,
            quota_gate=(
                QuotaGate(
                    settings.quota_db,
                    min_interval_s=settings.quota_min_interval_s,
                    rpm=settings.quota_rpm,
                    input_tpm=settings.quota_input_tpm,
                    daily_cap=settings.quota_daily_cap,
                    source=settings.quota_source,
                )
                if settings.quota_db
                else None
            ),
        )

    async def ainvoke(self, model: Any, messages: list[BaseMessage]) -> Any:
        """Invoke a LangChain chat model under the shared policy.

        Every LLM request in the project passes here, so secrets are removed here."""
        messages = [_redacted(m) for m in messages]
        gate = self._quota_gate
        # With the global quota gate on, a provider 429 means another workload or
        # the provider's own window is exhausted: never retry it (that would burn
        # quota); surface it so the campaign stops. Without the gate, keep the
        # historical behaviour (429 is retried with backoff).
        transient = (
            tuple(e for e in TRANSIENT_EXCEPTIONS if e is not RateLimitError)
            if gate is not None
            else TRANSIENT_EXCEPTIONS
        )
        retryer: AsyncRetrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_retries + 1),
            wait=self._wait
            if gate is not None
            else wait_exponential(multiplier=self._retry_base_delay, max=self._retry_max_delay),
            retry=retry_if_exception_type(transient),
            reraise=True,
        )
        async for attempt in retryer:
            with attempt:
                waited = time.perf_counter()
                await self._rate_limiter.acquire()
                row = await gate.acquire(self._last_in_tokens) if gate is not None else None
                cell = LLM_RATE_WAIT.get()
                if cell is not None:
                    cell[0] += time.perf_counter() - waited
                self.attempts += 1
                try:
                    if self._timeout_s is not None:
                        result = await asyncio.wait_for(model.ainvoke(messages), self._timeout_s)
                    else:
                        result = await model.ainvoke(messages)
                except BaseException:
                    self.failed_attempts += 1
                    if gate is not None and row is not None:
                        gate.record(row, ok=False)
                    raise
                if gate is not None and row is not None:
                    usage: Any = getattr(result, "usage_metadata", None) or {}
                    in_tok = int(usage.get("input_tokens", 0))
                    self._last_in_tokens = in_tok
                    gate.record(
                        row,
                        ok=True,
                        in_tokens=in_tok,
                        out_tokens=int(usage.get("output_tokens", 0)),
                    )
                return result
        raise RuntimeError("unreachable: AsyncRetrying exhausted")

    def _wait(self, state: RetryCallState) -> float:
        """Bounded exponential backoff with full jitter; a provider Retry-After
        header, when present, is honoured (capped at retry_max_delay)."""
        exc = state.outcome.exception() if state.outcome else None
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        try:
            retry_after = float(headers.get("retry-after", ""))
        except (TypeError, ValueError):
            retry_after = 0.0
        jitter = wait_random_exponential(
            multiplier=self._retry_base_delay, max=self._retry_max_delay
        )(state)
        return min(self._retry_max_delay, max(retry_after, jitter))

    async def structured_call(
        self, model: Any, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any], int, int]:
        """Get one structured result from the model via a single bound tool.

        Returns (args, input_tokens, output_tokens). Robust to parallel execution:
        the result is keyed only by this call's own prompt, not call order.
        """

        async def _record(**_: Any) -> str:
            return "ok"

        tool = StructuredTool.from_function(
            coroutine=_record,
            name="record",
            description="Record the structured result for this step.",
            args_schema=schema,
        )
        bound = model.bind_tools([tool])
        ai = await self.ainvoke(bound, [SystemMessage(content=system), HumanMessage(content=user)])
        usage: Any = ai.usage_metadata or {}
        in_tok, out_tok = int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
        raw: dict[str, Any] = ai.tool_calls[0]["args"] if ai.tool_calls else {}
        # P11-2: validate the structured output against its schema. Malformed or
        # missing output yields an empty dict — callers must treat that as a
        # NON-answer (fail-closed), never as a permissive default.
        try:
            args: dict[str, Any] = schema.model_validate(raw).model_dump()
        except ValidationError:
            args = {}
        return args, in_tok, out_tok


# A process-wide default used when no invoker is injected (offline tests). Rate
# limiting and timeout are disabled; retry is still transient-only.
DEFAULT_INVOKER = LLMInvoker()


def build_chat_model(settings: LLMSettings, *, model_name: str | None = None) -> ChatLiteLLM:
    """Construct a ``ChatLiteLLM`` for the configured provider/model.

    ``model_name`` overrides the model (used for cost-aware routing — e.g. a
    cheaper model for easy steps). The API key is exported to the provider's
    standard env var (how LiteLLM authenticates); it is never logged or hardcoded.
    """
    spec = get_provider_spec(settings.provider)
    if settings.api_key is not None and spec.api_key_env and not os.environ.get(spec.api_key_env):
        # Not setdefault: a container env can define the variable as "" (compose
        # ${VAR:-}), and setdefault would keep that empty value (Phase 15 bug).
        os.environ[spec.api_key_env] = settings.api_key.get_secret_value()
    return ChatLiteLLM(
        model=resolve_model(settings.provider, model_name or settings.model),
        temperature=settings.temperature,
    )


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Best-effort theoretical USD cost via LiteLLM's price table (0.0 if unknown)."""
    try:
        from litellm import cost_per_token

        prompt_cost, completion_cost = cost_per_token(
            model=model, prompt_tokens=input_tokens, completion_tokens=output_tokens
        )
        return float(prompt_cost + completion_cost)
    except Exception:
        return 0.0
