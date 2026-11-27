"""Build a provider-independent LangChain chat model from our settings.

Only the LangChain-based architectures (V2+) import this, so the core LLM layer
stays free of LangChain. Provider/model still come from config — LangChain talks
to the provider through LiteLLM, exactly like our own client does.
"""

from __future__ import annotations

import os

from langchain_litellm import ChatLiteLLM

from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.llm.provider import get_provider_spec, resolve_model


def build_chat_model(settings: LLMSettings) -> ChatLiteLLM:
    """Construct a ``ChatLiteLLM`` for the configured provider/model.

    The API key is exported to the provider's standard env var (the mechanism
    LiteLLM uses to authenticate); it is never logged or hardcoded.
    """
    spec = get_provider_spec(settings.provider)
    if settings.api_key is not None and spec.api_key_env:
        os.environ.setdefault(spec.api_key_env, settings.api_key.get_secret_value())
    return ChatLiteLLM(
        model=resolve_model(settings.provider, settings.model),
        temperature=settings.temperature,
    )
