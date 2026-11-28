"""Unit tests for env-driven, provider-independent settings."""

from __future__ import annotations

import pytest

from opspilot_ai.config.settings import LLMProvider, Settings


def test_defaults_are_gemini() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.llm.provider is LLMProvider.GEMINI
    assert settings.llm.model == "gemini-flash-lite-latest"
    assert settings.llm.requests_per_minute == 15


def test_env_overrides_nested_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_LLM__PROVIDER", "openai")
    monkeypatch.setenv("OPSPILOT_LLM__MODEL", "gpt-4o-mini")
    monkeypatch.setenv("OPSPILOT_LLM__REQUESTS_PER_MINUTE", "30")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.llm.provider is LLMProvider.OPENAI
    assert settings.llm.model == "gpt-4o-mini"
    assert settings.llm.requests_per_minute == 30


def test_api_key_is_not_leaked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_LLM__API_KEY", "super-secret-value")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert "super-secret-value" not in repr(settings)
    assert settings.llm.api_key is not None
    assert settings.llm.api_key.get_secret_value() == "super-secret-value"


def test_model_tiers_fall_back_to_default() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm.fast_model == s.llm.model
    assert s.llm.strong_model == s.llm.model


def test_model_tiers_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_LLM__MODEL_FAST", "gemini-flash-lite-latest")
    monkeypatch.setenv("OPSPILOT_LLM__MODEL_STRONG", "gemini-2.5-pro")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm.fast_model == "gemini-flash-lite-latest"
    assert s.llm.strong_model == "gemini-2.5-pro"


def test_provider_accepts_all_configured_providers() -> None:
    for provider in ("gemini", "anthropic", "openai", "groq", "openrouter", "bedrock", "mock"):
        assert LLMProvider(provider)
