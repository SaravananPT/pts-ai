"""Shared pytest fixtures and live-test gating."""

from __future__ import annotations

import pytest

from opspilot_ai.config.settings import LLMProvider, LLMSettings


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live",
        action="store_true",
        default=False,
        help="Run live (billable) LLM tests against the configured provider.",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip ``@pytest.mark.live`` tests unless ``--run-live`` is passed."""
    if config.getoption("--run-live"):
        return
    skip_live = pytest.mark.skip(reason="live LLM test; pass --run-live to enable")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture
def fast_llm_settings() -> LLMSettings:
    """LLM settings tuned for tests: no rate limit, tiny retry backoff."""
    return LLMSettings(
        provider=LLMProvider.GEMINI,
        model="gemini-2.5-flash",
        requests_per_minute=0,
        max_retries=2,
        retry_base_delay=0.001,
        retry_max_delay=0.01,
        timeout_seconds=5.0,
    )
