"""Unit tests for the provider-independent LLM data contracts."""

from __future__ import annotations

from opspilot_ai.schemas.llm import LLMResponse, Message, Role, TokenUsage, ToolCall


def test_message_constructors_set_role() -> None:
    assert Message.system("s").role is Role.SYSTEM
    assert Message.user("u").role is Role.USER
    assert Message.assistant("a").role is Role.ASSISTANT


def test_message_to_wire_minimal() -> None:
    wire = Message.user("hello").to_wire()
    assert wire == {"role": "user", "content": "hello"}


def test_message_to_wire_with_tool_calls() -> None:
    msg = Message(
        role=Role.ASSISTANT,
        content=None,
        tool_calls=[ToolCall(id="c1", name="get_logs", arguments='{"svc":"api"}')],
    )
    wire = msg.to_wire()
    assert wire["role"] == "assistant"
    assert wire["tool_calls"][0]["function"]["name"] == "get_logs"
    assert wire["tool_calls"][0]["type"] == "function"


def test_tool_call_wire_format() -> None:
    tc = ToolCall(id="c1", name="f", arguments="{}")
    assert tc.to_wire() == {
        "id": "c1",
        "type": "function",
        "function": {"name": "f", "arguments": "{}"},
    }


def test_token_usage_addition() -> None:
    a = TokenUsage(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    b = TokenUsage(prompt_tokens=10, completion_tokens=20, total_tokens=30)
    total = a + b
    assert total.prompt_tokens == 11
    assert total.completion_tokens == 22
    assert total.total_tokens == 33


def test_llm_response_has_tool_calls() -> None:
    r = LLMResponse(content="x", model="m")
    assert r.has_tool_calls is False
    r2 = LLMResponse(
        content="",
        model="m",
        tool_calls=[ToolCall(id="c", name="n", arguments="{}")],
    )
    assert r2.has_tool_calls is True
