"""Unit tests for the provider registry and model resolution."""

from __future__ import annotations

import pytest

from opspilot_ai.config.settings import LLMProvider
from opspilot_ai.llm.provider import PROVIDER_REGISTRY, get_provider_spec, resolve_model


def test_every_provider_has_a_spec() -> None:
    for provider in LLMProvider:
        assert provider in PROVIDER_REGISTRY


def test_resolve_prefixes_bare_model() -> None:
    assert resolve_model(LLMProvider.GEMINI, "gemini-2.5-flash") == "gemini/gemini-2.5-flash"
    assert resolve_model(LLMProvider.GROQ, "llama-3.3-70b") == "groq/llama-3.3-70b"


def test_resolve_passes_through_qualified_model() -> None:
    # Already carries a slug -> returned unchanged.
    assert resolve_model(LLMProvider.GEMINI, "openai/gpt-4o") == "openai/gpt-4o"


def test_bedrock_has_no_api_key_env() -> None:
    assert get_provider_spec(LLMProvider.BEDROCK).api_key_env is None


@pytest.mark.parametrize(
    ("provider", "env"),
    [
        (LLMProvider.GEMINI, "GEMINI_API_KEY"),
        (LLMProvider.ANTHROPIC, "ANTHROPIC_API_KEY"),
        (LLMProvider.OPENAI, "OPENAI_API_KEY"),
        (LLMProvider.GROQ, "GROQ_API_KEY"),
        (LLMProvider.OPENROUTER, "OPENROUTER_API_KEY"),
    ],
)
def test_api_key_env_mapping(provider: LLMProvider, env: str) -> None:
    assert get_provider_spec(provider).api_key_env == env
