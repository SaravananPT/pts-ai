"""Remove secrets and personal data from text before it leaves this process.

Logs routinely contain passwords, tokens, emails and card numbers. They are not
needed to find a root cause, so they must not reach an LLM provider or be stored with
a diagnosis. Applied in two places: where log lines are read, and again at the single
point where every LLM request is sent, as a second line of defence.

Pattern-based, so it is best effort: it catches common, recognisable formats, not
every possible secret or name. Repeats are bounded, because log lines are untrusted
and an unbounded pattern could be made to run for minutes. Ordinary failure text
("token expired", "missing required env var PAYMENT_API_KEY") is left alone, because
the diagnosis needs it.
"""

from __future__ import annotations

import re
from typing import Any

# A field name ENDING in one of these: "db_password", "PAYMENT_API_KEY", "accessToken",
# but not "tokenizer" or "tokens".
_NAMES = (
    r"[\w.-]{0,40}(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key(?:[_-]?id)?"
    r"|private[_-]?key|secret[_-]?key|credentials?|session[_-]?id)"
)
# Ordinary words after "password:" describe a failure; the diagnosis needs them.
_PROSE = (
    r"(?:missing|invalid|expired|required|incorrect|rejected|denied|not|failed|failure|timeout"
    r"|unauthorized|is|was|has|cannot|must|null|none|empty|authentication)(?![\w!@#$%^&*-])"
)

_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
        ),
        "<redacted:private-key>",
    ),
    # user:password@ in a connection string
    (
        re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://[^\s:/@]{0,200}):[^\s@]{1,500}@", re.I),
        r"\1:<redacted>@",
    ),
    # Whole cookie headers: any cookie can be a session.
    (re.compile(r"(\b(?:set-)?cookie[\"']?\s*[:=]\s*)[^\r\n]+", re.I), r"\1<redacted>"),
    (
        re.compile(r"(\bauthorization[\"']?\s*[:=]\s*[\"']?(?:[A-Za-z]+\s+)?)[^\s\"',;]+", re.I),
        r"\1<redacted>",
    ),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1 <redacted>"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*"), "<redacted:jwt>"),
    (
        re.compile(
            r"\b(?:sk|pk|rk)[-_](?:live|test|ant|proj)?[-_]?[A-Za-z0-9_-]{12,}"
            r"|\bgh[pousr]_[A-Za-z0-9]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
            r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[\w-]{30,}"
        ),
        "<redacted:key>",
    ),
    # name=value, name: value and "name": "value"
    (
        re.compile(
            rf"""(\b{_NAMES}["']?\s*[:=]\s*)(?!["']?<redacted|["']?{_PROSE})"""
            r"""("[^"]*"|'[^']*'|[^\s,;&}]+)""",
            re.I,
        ),
        r"\1<redacted>",
    ),
    (re.compile(r"\b[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,5}\b"), "<redacted:email>"),
)
_SENSITIVE_KEY = re.compile(rf"(?:{_NAMES}|authorization|(?:set-)?cookie)", re.I)
_CARD = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return "<redacted:card>" if _luhn(digits) else match.group()


def redact(text: str) -> str:
    """``text`` with recognisable secrets, emails and card numbers removed."""
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return _CARD.sub(_card, text)


def redact_value(value: Any, key: str = "") -> Any:
    """``redact`` for structured data: also hides values whose field name is sensitive."""
    if isinstance(value, dict):
        return {k: redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v, key) for v in value]
    if isinstance(value, str):
        if _SENSITIVE_KEY.fullmatch(key) and value:
            return "<redacted>"
        return redact(value)
    return value
