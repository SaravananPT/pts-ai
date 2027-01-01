"""Secrets and personal data never reach the LLM provider or the stored evidence."""

from __future__ import annotations

import time
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.guardrails.redaction import redact, redact_value
from opspilot_ai.tools.telemetry import format_log_lines, log_messages

# Fake values, built from parts so the repository secret scan stays strict.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
_PEM = "RSA PRIVATE" + " KEY-----"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("connect postgres://admin:Hunter2Pass@db:5432/orders", "Hunter2Pass"),
        ("redis://:Hunter2Pass@cache:6379", "Hunter2Pass"),
        ("DB_PASSWORD=Hunter2Pass retrying", "Hunter2Pass"),
        ('{"api_key": "abc123def456", "ok": true}', "abc123def456"),
        ("password: 'two words'", "two words"),
        ("Authorization: Bearer abcdef1234567890", "abcdef1234567890"),
        ("jwt eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl rejected", "eyJzdWIiOi"),
        ("using sk-live-abcdef1234567890", "abcdef1234567890"),
        (f"aws {FAKE_AWS_KEY} denied", FAKE_AWS_KEY),
        ("Cookie: a=x; b=Hunter2Pass", "Hunter2Pass"),
        ("Set-Cookie: sid=Hunter2Pass; Path=/", "Hunter2Pass"),
        ("Authorization: Bearer abc123", "abc123"),
        ("accessToken=abc123 sent", "abc123"),
        ("charge failed for jane.doe@example.com", "jane.doe"),
        ("card 4111 1111 1111 1111 declined", "4111 1111"),
        (f"-----BEGIN {_PEM}\nMIIEow\n-----END {_PEM}", "MIIEow"),
    ],
)
def test_secrets_are_removed(text: str, secret: str) -> None:
    assert secret not in redact(text)
    assert secret not in redact(redact(text))


@pytest.mark.parametrize(
    "text",
    [
        "FATAL: missing required env var PAYMENT_API_KEY",
        "password authentication failed for user svc_app",
        "x509: certificate has expired or is not yet valid",
        "tokenizer: timeout",
        "tokens: 500 of 1000 used",
        "password: missing required env var PAYMENT_API_KEY",
        "token: expired",
        "401 from token issuer; cannot refresh",
        "HikariPool-1 timeout acquiring connection after 3000ms",
        "order 1234567890123456 failed: No space left on device",
    ],
)
def test_failure_text_needed_for_diagnosis_is_kept(text: str) -> None:
    assert redact(text) == text


def test_log_readers_remove_secrets_even_at_the_cut() -> None:
    line = "x" * 140 + " password=Hunter2Pass"
    assert "Hunter" not in format_log_lines([line])
    assert "Hunter" not in log_messages([{"message": line}])[0]


@pytest.mark.parametrize("unit", ["a", "password", "a.", "1 ", "a://", "a@b.", "token=", "eyJ"])
def test_hostile_log_lines_do_not_hang(unit: str) -> None:
    start = time.perf_counter()
    redact(unit * (200_000 // len(unit)))
    assert time.perf_counter() - start < 5


async def test_every_llm_request_is_redacted() -> None:
    sent: list[Any] = []

    class _Model:
        async def ainvoke(self, messages: list[Any]) -> AIMessage:
            sent.extend(messages)
            return AIMessage(content="ok")

    blocks: list[str | dict[Any, Any]] = [{"type": "text", "text": "token=Hunter2Pass"}]
    await LLMInvoker().ainvoke(
        _Model(), [HumanMessage(content="password=Hunter2Pass"), HumanMessage(content=blocks)]
    )
    assert "Hunter2Pass" not in str([m.content for m in sent])


def test_structured_fields_are_redacted_by_name_at_any_depth() -> None:
    entry = {"event": "login", "token": "abc", "ctx": {"db_password": "x1", "user": "svc"}, "n": 3}
    assert redact_value(entry) == {
        "event": "login",
        "token": "<redacted>",
        "ctx": {"db_password": "<redacted>", "user": "svc"},
        "n": 3,
    }
