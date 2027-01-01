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
    # Global cross-process quota gate (Phase 15 live campaign). When set, every
    # provider attempt from every OpsPilot process using this file is reserved in
    # one SQLite ledger: min interval, RPM, input TPM and a per-Pacific-day cap.
    quota_db: str | None = None
    quota_min_interval_s: float = Field(default=5.0, ge=0)
    quota_rpm: int = Field(default=12, gt=0)
    quota_input_tpm: int = Field(default=200_000, gt=0)
    quota_daily_cap: int = Field(default=480, gt=0)
    quota_source: str = "orchestrator"

    @property
    def fast_model(self) -> str:
        return self.model_fast or self.model

    @property
    def strong_model(self) -> str:
        return self.model_strong or self.model


class A2ASettings(BaseModel):
    """Configuration for the V5 distributed A2A specialist agents.

    Endpoints, timeouts, retries and the shared bearer key are env-driven
    (``OPSPILOT_A2A__*``) so the orchestrator and the containerized agents are
    configured without code changes. ``role``/``host``/``port`` configure a single
    agent *server* process (one image, role via env — mirrors the simulation).
    """

    # Orchestrator (client) side: where to reach each specialist.
    telemetry_url: str = "http://127.0.0.1:41241"
    dependency_url: str = "http://127.0.0.1:41242"
    # Shared bearer token; when unset, auth is disabled (local dev/tests).
    api_key: SecretStr | None = None
    # Phase 15 (G9): short-lived, audience-bound JWTs per call (see a2a/auth.py).
    # When set, agents REQUIRE a valid JWT and the static api_key is not accepted.
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "opspilot-orchestrator"
    jwt_ttl_seconds: int = Field(default=60, gt=0, le=300)
    jwt_leeway_seconds: int = Field(default=5, ge=0, le=60)
    # Shared jti replay store (SQLite file). Unset = per-process memory cache.
    # Point replicas of one agent at the same file (shared volume) to block a
    # token replayed against another replica.
    replay_db: str | None = None
    # Per-request reliability knobs (client side).
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    request_timeout_seconds: float = Field(default=45.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    retry_base_delay: float = Field(default=0.5, gt=0)
    # Server side: this process's role and bind address.
    role: str = "telemetry"  # telemetry | dependency
    host: str = "127.0.0.1"  # uvicorn BIND address (0.0.0.0 inside a container)
    port: int = 41241
    # The host clients should dial — what the Agent Card advertises. In Docker the
    # bind host is 0.0.0.0 but the card must advertise a reachable address
    # (127.0.0.1 for a host-side orchestrator reaching a published port).
    advertise_host: str = "127.0.0.1"


class Settings(BaseSettings):
    """Root application settings."""

    model_config = SettingsConfigDict(
        env_prefix="OPSPILOT_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # An empty value means "unset" (compose passes ${VAR:-} as ""), so an empty
        # secret can never silently become a configured-but-blank credential.
        env_ignore_empty=True,
    )

    environment: str = "local"
    log_level: str = "INFO"
    log_json: bool = False

    # API key for the FastAPI backend. If unset, auth is disabled (local dev).
    # Role: operator (diagnose, propose remediation, read).
    api_key: SecretStr | None = None
    # Phase 15: a SEPARATE key for the approver role (approve/reject, execute).
    # Unset = approval endpoints refuse every request (fail closed).
    approver_api_key: SecretStr | None = None
    # Durable remediation workflow state (SQLite).
    remediation_db: str = "data/remediation.db"
    # Executing a restart over HTTP touches the simulation's containers. Off by
    # default; even when on, only allowlisted actions on simulated services run.
    remediation_execution_enabled: bool = False
    # Phase 15 API protection (process-local; see api/limits.py).
    api_rate_per_minute: float = Field(default=60.0, gt=0)
    api_burst: int = Field(default=20, ge=1)
    api_max_concurrent_diagnoses: int = Field(default=2, ge=1)
    api_max_body_bytes: int = Field(default=65_536, ge=1024)
    # Bind address. 127.0.0.1 locally; 0.0.0.0 inside the API container.
    api_host: str = "127.0.0.1"
    # Host-port offset of the simulation (8080+offset ... 8082+offset), for hosts
    # where 8080-8082 are taken by something else. Must match the compose env.
    sim_port_offset: int = Field(default=0, ge=0, le=50_000)
    # JSON file describing your own services; unset = the built-in simulation.
    topology_file: str | None = None
    # Live diagnosis looks at what changed during this many seconds, not at counters
    # since each service started. 0 reads the raw counters.
    telemetry_window_s: float = Field(default=5.0, ge=0, le=60)
    # Read-only directory of committed benchmark results served to the console.
    benchmarks_dir: str = "benchmarks"
    # Browser origins allowed to call the API (the Vite dev server by default).
    api_cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    api_port: int = 8000

    # Langfuse LLM observability (cloud, opt-in). Tracing is enabled only when
    # both keys are present. Host defaults to Langfuse cloud.
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    llm: LLMSettings = Field(default_factory=LLMSettings)
    a2a: A2ASettings = Field(default_factory=A2ASettings)

    @property
    def langfuse_enabled(self) -> bool:
        return self.langfuse_public_key is not None and self.langfuse_secret_key is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton (cached)."""
    return Settings()
