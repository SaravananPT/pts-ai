"""Different models for different agents are configuration, not code."""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.config.settings import LLMSettings


def _models(**kw: str) -> tuple[str, str]:
    settings = LLMSettings(model="main-model", api_key=SecretStr("test"), **kw)  # type: ignore[arg-type]
    v4e: Any = build_architecture("v4e", llm_settings=settings)
    return v4e._fast.model, v4e._strong.model


def test_specialists_use_the_fast_model_and_rca_uses_the_strong_one() -> None:
    fast, strong = _models(model_fast="small-model", model_strong="big-model")
    assert fast.endswith("small-model")
    assert strong.endswith("big-model")


def test_every_agent_uses_the_main_model_by_default() -> None:
    fast, strong = _models()
    assert fast == strong
    assert fast.endswith("main-model")
