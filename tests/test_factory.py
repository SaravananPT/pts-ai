"""Unit tests for the LLM client factory."""

from __future__ import annotations

from opspilot_ai.config.settings import LLMProvider, LLMSettings, Settings
from opspilot_ai.llm.client import LiteLLMClient
from opspilot_ai.llm.factory import build_llm_client
from opspilot_ai.llm.mock import MockLLMClient


def test_mock_provider_builds_mock_client() -> None:
    settings = LLMSettings(provider=LLMProvider.MOCK, model="mock-1")
    client = build_llm_client(settings)
    assert isinstance(client, MockLLMClient)
    assert client.model == "mock/mock-1"


def test_real_provider_builds_litellm_client() -> None:
    settings = LLMSettings(provider=LLMProvider.GEMINI, model="gemini-2.5-flash")
    client = build_llm_client(settings)
    assert isinstance(client, LiteLLMClient)
    assert client.model == "gemini/gemini-2.5-flash"


def test_accepts_root_settings() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    client = build_llm_client(settings)
    assert isinstance(client, LiteLLMClient)
