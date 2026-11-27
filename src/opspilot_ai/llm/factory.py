"""Construct the configured :class:`LLMClient` from settings.

This is the single seam agents use to obtain an LLM client. Swapping providers
(or dropping to the offline mock) is a configuration change, never a code
change.
"""

from __future__ import annotations

from opspilot_ai.config.settings import LLMProvider, LLMSettings, Settings, get_settings
from opspilot_ai.llm.base import LLMClient
from opspilot_ai.llm.client import LiteLLMClient
from opspilot_ai.llm.mock import MockLLMClient


def build_llm_client(settings: Settings | LLMSettings | None = None) -> LLMClient:
    """Return an :class:`LLMClient` for the configured provider.

    Accepts the root :class:`Settings`, a bare :class:`LLMSettings`, or ``None``
    (loads the process settings singleton).
    """
    llm_settings = _resolve_llm_settings(settings)
    if llm_settings.provider is LLMProvider.MOCK:
        return MockLLMClient(model=f"mock/{llm_settings.model}")
    return LiteLLMClient(llm_settings)


def _resolve_llm_settings(settings: Settings | LLMSettings | None) -> LLMSettings:
    if settings is None:
        return get_settings().llm
    if isinstance(settings, Settings):
        return settings.llm
    return settings
