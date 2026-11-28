"""Build a provider-independent LangChain chat model from our settings.

Only the LangChain-based architectures (V2+) import this, so the core LLM layer
stays free of LangChain. Provider/model still come from config — LangChain talks
to the provider through LiteLLM, exactly like our own client does.
"""

from __future__ import annotations

import os
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool
from langchain_litellm import ChatLiteLLM
from pydantic import BaseModel
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.llm.provider import get_provider_spec, resolve_model


async def ainvoke_with_retry(
    model: Any, messages: list[BaseMessage], *, max_retries: int = 3
) -> Any:
    """Invoke a LangChain chat model, retrying transient failures (e.g. 429s)
    with exponential backoff. ChatLiteLLM has no built-in retry, so a burst of
    calls on a free tier would otherwise crash mid-run."""
    retryer: AsyncRetrying = AsyncRetrying(
        stop=stop_after_attempt(max_retries + 1),
        wait=wait_exponential(multiplier=1.0, max=20.0),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    async for attempt in retryer:
        with attempt:
            return await model.ainvoke(messages)
    raise RuntimeError("unreachable: AsyncRetrying exhausted")


def build_chat_model(settings: LLMSettings, *, model_name: str | None = None) -> ChatLiteLLM:
    """Construct a ``ChatLiteLLM`` for the configured provider/model.

    ``model_name`` overrides the model (used for cost-aware routing — e.g. a
    cheaper model for easy steps). The API key is exported to the provider's
    standard env var (how LiteLLM authenticates); it is never logged or hardcoded.
    """
    spec = get_provider_spec(settings.provider)
    if settings.api_key is not None and spec.api_key_env:
        os.environ.setdefault(spec.api_key_env, settings.api_key.get_secret_value())
    return ChatLiteLLM(
        model=resolve_model(settings.provider, model_name or settings.model),
        temperature=settings.temperature,
    )


async def structured_call(
    model: Any, system: str, user: str, schema: type[BaseModel]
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
    ai = await ainvoke_with_retry(
        bound, [SystemMessage(content=system), HumanMessage(content=user)]
    )
    usage: Any = ai.usage_metadata or {}
    args: dict[str, Any] = ai.tool_calls[0]["args"] if ai.tool_calls else {}
    return args, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))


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
