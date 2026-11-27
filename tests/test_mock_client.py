"""Unit tests for the offline mock LLM client."""

from __future__ import annotations

import pytest

from opspilot_ai.llm.mock import MockLLMClient
from opspilot_ai.schemas.llm import LLMResponse, Message, TokenUsage


async def test_scripted_string_responses_in_order() -> None:
    client = MockLLMClient(["first", "second"])
    r1 = await client.complete([Message.user("a")])
    r2 = await client.complete([Message.user("b")])
    assert r1.content == "first"
    assert r2.content == "second"


async def test_records_received_messages() -> None:
    client = MockLLMClient(["ok"])
    await client.complete([Message.user("hello")])
    assert client.calls[0][0].content == "hello"


async def test_responder_callable() -> None:
    def echo(messages: list[Message]) -> LLMResponse:
        return LLMResponse(content=f"echo:{messages[-1].content}", model="mock/mock-1")

    client = MockLLMClient(responder=echo)
    r = await client.complete([Message.user("ping")])
    assert r.content == "echo:ping"


async def test_usage_is_tracked() -> None:
    resp = LLMResponse(
        content="x",
        model="mock/mock-1",
        usage=TokenUsage(prompt_tokens=3, completion_tokens=4, total_tokens=7),
        cost_usd=0.01,
    )
    client = MockLLMClient([resp])
    await client.complete([Message.user("a")])
    assert client.usage_total.calls == 1
    assert client.usage_total.usage.total_tokens == 7
    assert client.usage_total.cost_usd == pytest.approx(0.01)


async def test_exhaustion_raises() -> None:
    client = MockLLMClient(["only"])
    await client.complete([Message.user("a")])
    with pytest.raises(RuntimeError, match="exhausted"):
        await client.complete([Message.user("b")])


def test_rejects_both_responses_and_responder() -> None:
    with pytest.raises(ValueError, match="either"):
        MockLLMClient(["x"], responder=lambda _m: LLMResponse(content="", model="m"))
