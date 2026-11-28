"""Tests for opt-in Langfuse observability wiring (no network)."""

from __future__ import annotations

import litellm
import pytest

from opspilot_ai.config.settings import Settings
from opspilot_ai.observability import configure_observability


@pytest.fixture(autouse=True)
def _clean_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate the global litellm callback lists per test.
    monkeypatch.setattr(litellm, "success_callback", [])
    monkeypatch.setattr(litellm, "failure_callback", [])
    for var in (
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
        "OPSPILOT_LANGFUSE_PUBLIC_KEY",
        "OPSPILOT_LANGFUSE_SECRET_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_disabled_without_keys(tmp_path: object) -> None:
    from pathlib import Path

    # Point at a non-existent env file so the real .env (which may hold keys) is
    # not read — this test must exercise the genuinely-unconfigured path.
    settings = Settings(_env_file=str(Path(str(tmp_path)) / "none.env"))  # type: ignore[call-arg]
    assert settings.langfuse_enabled is False
    assert configure_observability(settings) is False
    assert "langfuse_otel" not in litellm.success_callback


def test_enabled_registers_callbacks_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        langfuse_public_key="pk-123",
        langfuse_secret_key="sk-456",
        langfuse_host="https://cloud.langfuse.com",
    )
    assert settings.langfuse_enabled is True
    assert configure_observability(settings) is True
    assert "langfuse_otel" in litellm.success_callback
    assert "langfuse_otel" in litellm.failure_callback

    import os

    assert os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-123"
    assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-456"


def test_idempotent_no_duplicate_callbacks() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, langfuse_public_key="pk", langfuse_secret_key="sk"
    )
    configure_observability(settings)
    configure_observability(settings)
    assert litellm.success_callback.count("langfuse_otel") == 1


def test_keys_not_leaked_in_settings_repr() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, langfuse_public_key="pk-secret", langfuse_secret_key="sk-secret"
    )
    assert "pk-secret" not in repr(settings)
    assert "sk-secret" not in repr(settings)
