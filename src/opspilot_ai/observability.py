"""Langfuse LLM observability — opt-in, cloud, zero local footprint.

Because the entire stack (direct client and LangChain agents) routes through
LiteLLM, registering LiteLLM's Langfuse callback once per process traces *every*
LLM call — tokens, latency, cost, inputs/outputs, errors — with no per-call
instrumentation. Enabled only when both Langfuse keys are configured.
"""

from __future__ import annotations

import os

from opspilot_ai.config.settings import Settings
from opspilot_ai.logging import get_logger

logger = get_logger(__name__)

# Langfuse v3/v4 is OpenTelemetry-based; LiteLLM's modern integration for it is
# the "langfuse_otel" callback (the legacy "langfuse" callback targets the v2 SDK).
_LANGFUSE_CALLBACK = "langfuse_otel"


def configure_observability(settings: Settings) -> bool:
    """Register the LiteLLM -> Langfuse callback if keys are configured.

    Returns True if tracing was enabled. Idempotent and safe to call at every
    process entrypoint. Keys are passed to LiteLLM via the standard ``LANGFUSE_*``
    environment variables (the mechanism LiteLLM reads); they are never logged.
    """
    if not settings.langfuse_enabled:
        return False

    assert settings.langfuse_public_key is not None  # narrowed by langfuse_enabled
    assert settings.langfuse_secret_key is not None
    os.environ.setdefault("LANGFUSE_PUBLIC_KEY", settings.langfuse_public_key.get_secret_value())
    os.environ.setdefault("LANGFUSE_SECRET_KEY", settings.langfuse_secret_key.get_secret_value())
    os.environ.setdefault("LANGFUSE_HOST", settings.langfuse_host)

    import litellm

    for cb in ("success_callback", "failure_callback"):
        callbacks: list[str] = getattr(litellm, cb)
        if _LANGFUSE_CALLBACK not in callbacks:
            callbacks.append(_LANGFUSE_CALLBACK)

    logger.info("observability.langfuse_enabled", host=settings.langfuse_host)
    return True
