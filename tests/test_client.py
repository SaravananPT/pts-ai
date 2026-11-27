"""Unit tests for the LiteLLM-backed client.

``litellm.acompletion`` and ``litellm.completion_cost`` are monkeypatched, so no
network call or API key is required.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from litellm.exceptions import Timeout

from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.llm.client import LiteLLMClient
from opspilot_ai.schemas.llm import Message


def _fake_response(
    content: str = "hello",
    *,
    with_tool_call: bool = False,
    model: str = "gemini/gemini-2.5-flash",
) -> SimpleNamespace:
    tool_calls = None
    if with_tool_call:
        function = SimpleNamespace(name="get_logs", arguments='{"service":"api"}')
        tool_calls = [SimpleNamespace(id="call_1", function=function)]
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(choices=[choice], usage=usage, model=model)


async def test_complete_parses_response(
    monkeypatch: pytest.MonkeyPatch, fast_llm_settings: LLMSettings
) -> None:
    async def fake_acompletion(**_kwargs: Any) -> SimpleNamespace:
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.00042)

    client = LiteLLMClient(fast_llm_settings)
    response = await client.complete([Message.user("hi")])

    assert response.content == "hello"
    assert response.usage.total_tokens == 15
    assert response.cost_usd == pytest.approx(0.00042)
    assert response.finish_reason == "stop"
    assert client.usage_total.calls == 1
    assert client.usage_total.cost_usd == pytest.approx(0.00042)


async def test_complete_parses_tool_calls(
    monkeypatch: pytest.MonkeyPatch, fast_llm_settings: LLMSettings
) -> None:
    async def fake_acompletion(**_kwargs: Any) -> SimpleNamespace:
        return _fake_response(content="", with_tool_call=True)

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)

    client = LiteLLMClient(fast_llm_settings)
    response = await client.complete([Message.user("investigate")])

    assert response.has_tool_calls
    assert response.tool_calls[0].name == "get_logs"
    assert response.tool_calls[0].arguments == '{"service":"api"}'


async def test_build_params_includes_overrides(
    monkeypatch: pytest.MonkeyPatch, fast_llm_settings: LLMSettings
) -> None:
    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)

    client = LiteLLMClient(fast_llm_settings)
    tools = [{"type": "function", "function": {"name": "f"}}]
    await client.complete(
        [Message.user("hi")],
        temperature=0.7,
        max_tokens=256,
        tools=tools,
        response_format={"type": "json_object"},
    )

    assert captured["model"] == "gemini/gemini-2.5-flash"
    assert captured["temperature"] == 0.7
    assert captured["max_tokens"] == 256
    assert captured["tools"] == tools
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["messages"] == [{"role": "user", "content": "hi"}]


async def test_api_key_passed_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)

    settings = LLMSettings(api_key="k-123", requests_per_minute=0)  # type: ignore[arg-type]
    client = LiteLLMClient(settings)
    await client.complete([Message.user("hi")])
    assert captured["api_key"] == "k-123"


async def test_retries_transient_errors_then_succeeds(
    monkeypatch: pytest.MonkeyPatch, fast_llm_settings: LLMSettings
) -> None:
    attempts = {"n": 0}

    async def flaky_acompletion(**_kwargs: Any) -> SimpleNamespace:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise Timeout(
                message="temporary", model="gemini/gemini-2.5-flash", llm_provider="gemini"
            )
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", flaky_acompletion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)

    client = LiteLLMClient(fast_llm_settings)  # max_retries=2 -> 3 attempts total
    response = await client.complete([Message.user("hi")])
    assert response.content == "hello"
    assert attempts["n"] == 3


async def test_retries_exhausted_reraises(
    monkeypatch: pytest.MonkeyPatch, fast_llm_settings: LLMSettings
) -> None:
    async def always_timeout(**_kwargs: Any) -> SimpleNamespace:
        raise Timeout(message="down", model="gemini/gemini-2.5-flash", llm_provider="gemini")

    monkeypatch.setattr(litellm, "acompletion", always_timeout)

    client = LiteLLMClient(fast_llm_settings)
    with pytest.raises(Timeout):
        await client.complete([Message.user("hi")])
