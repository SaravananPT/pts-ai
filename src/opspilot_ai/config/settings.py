"""Typed application settings, loaded from the environment.

All configuration flows through :class:`Settings`. Nothing in the codebase reads
``os.environ`` directly. LLM provider/model selection is env-driven so that no
provider identifier is hardcoded in agents or tools.

Environment variables use the ``OPSPILOT_`` prefix and ``__`` as the nested
delimiter, e.g.::

    OPSPILOT_LLM__PROVIDER=gemini
    OPSPILOT_LLM__MODEL=gemini-flash-lite-latest
    OPSPILOT_LLM__REQUESTS_PER_MINUTE=15
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(StrEnum):
    """Supported LLM providers. ``MOCK`` short-circuits to an offline client."""

    GEMINI = "gemini"
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GROQ = "groq"
    OPENROUTER = "openrouter"
    BEDROCK = "bedrock"
    MOCK = "mock"


class LLMSettings(BaseModel):
    """Provider-independent LLM configuration.

    ``model`` is the bare provider model name (e.g. ``gemini-flash-lite-latest``); the
    LLM client prefixes it with the provider slug for LiteLLM. If an API key is
    not set here, LiteLLM falls back to the provider's standard env var
    (``GEMINI_API_KEY``, ``ANTHROPIC_API_KEY``, ...).
    """

    provider: LLMProvider = LLMProvider.GEMINI
    model: str = "gemini-flash-lite-latest"
    # Cost-aware routing: optionally use a cheaper model for easy sub-tasks and a
    # stronger one for hard reasoning. Both fall back to `model` when unset.
    model_fast: str | None = None
    model_strong: str | None = None
    api_key: SecretStr | None = None

    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)

    # Reliability / cost controls.
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    retry_base_delay: float = Field(default=1.0, gt=0)
    retry_max_delay: float = Field(default=30.0, gt=0)
    # Client-side rate limit to respect free-tier quotas; 0 disables it.
    requests_per_minute: int = Field(default=15, ge=0)

    @property
    def fast_model(self) -> str:
        return self.model_fast or self.model

    @property
    def strong_model(self) -> str:
        return self.model_strong or self.model


class Settings(BaseSettings):
    """Root application settings."""

    model_config = SettingsConfigDict(
        env_prefix="OPSPILOT_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "local"
    log_level: str = "INFO"
    log_json: bool = False

    # API key for the FastAPI backend. If unset, auth is disabled (local dev).
    api_key: SecretStr | None = None

    # Langfuse LLM observability (cloud, opt-in). Tracing is enabled only when
    # both keys are present. Host defaults to Langfuse cloud.
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    llm: LLMSettings = Field(default_factory=LLMSettings)

    @property
    def langfuse_enabled(self) -> bool:
        return self.langfuse_public_key is not None and self.langfuse_secret_key is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton (cached)."""
    return Settings()
