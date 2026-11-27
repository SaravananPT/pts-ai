"""Provider registry: maps :class:`LLMProvider` to LiteLLM conventions.

This is the *only* place provider-specific strings live. Agents and tools never
reference a provider slug or model id directly — they receive an already
configured :class:`~opspilot_ai.llm.base.LLMClient`.
"""

from __future__ import annotations

from dataclasses import dataclass

from opspilot_ai.config.settings import LLMProvider


@dataclass(frozen=True)
class ProviderSpec:
    """Static facts LiteLLM needs to route a call to a provider."""

    slug: str
    """LiteLLM model prefix, e.g. ``gemini`` -> ``gemini/<model>``."""

    api_key_env: str | None
    """Standard env var LiteLLM reads for this provider's key, if any."""


# LiteLLM routing conventions. Verified against LiteLLM provider docs.
PROVIDER_REGISTRY: dict[LLMProvider, ProviderSpec] = {
    LLMProvider.GEMINI: ProviderSpec(slug="gemini", api_key_env="GEMINI_API_KEY"),
    LLMProvider.ANTHROPIC: ProviderSpec(slug="anthropic", api_key_env="ANTHROPIC_API_KEY"),
    LLMProvider.OPENAI: ProviderSpec(slug="openai", api_key_env="OPENAI_API_KEY"),
    LLMProvider.GROQ: ProviderSpec(slug="groq", api_key_env="GROQ_API_KEY"),
    LLMProvider.OPENROUTER: ProviderSpec(slug="openrouter", api_key_env="OPENROUTER_API_KEY"),
    # Bedrock authenticates via the AWS credential provider chain, not a key.
    LLMProvider.BEDROCK: ProviderSpec(slug="bedrock", api_key_env=None),
    LLMProvider.MOCK: ProviderSpec(slug="mock", api_key_env=None),
}


def get_provider_spec(provider: LLMProvider) -> ProviderSpec:
    """Return the :class:`ProviderSpec` for ``provider``."""
    return PROVIDER_REGISTRY[provider]


def resolve_model(provider: LLMProvider, model: str) -> str:
    """Build the fully-qualified LiteLLM model string.

    If ``model`` already carries a provider slug (contains ``/``) it is returned
    unchanged, so advanced users can pass an explicit LiteLLM id.
    """
    if "/" in model:
        return model
    spec = get_provider_spec(provider)
    return f"{spec.slug}/{model}"
