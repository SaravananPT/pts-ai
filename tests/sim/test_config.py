"""Tests for env-driven service configuration."""

from __future__ import annotations

import pytest

from opspilot_sim.config import Dependency, ServiceConfig


def test_defaults() -> None:
    cfg = ServiceConfig(_env_file=None)  # type: ignore[call-arg]
    assert cfg.service_name == "api-gateway"
    assert cfg.port == 8080
    assert cfg.dependencies == []


def test_dependencies_parsed_from_json_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIM_SERVICE_NAME", "order-service")
    monkeypatch.setenv(
        "SIM_DEPENDENCIES",
        '[{"name":"payment-service","url":"http://payment-service:8082","path":"/payments"}]',
    )
    cfg = ServiceConfig(_env_file=None)  # type: ignore[call-arg]
    assert cfg.service_name == "order-service"
    assert len(cfg.dependencies) == 1
    assert cfg.dependencies[0] == Dependency(
        name="payment-service", url="http://payment-service:8082", path="/payments"
    )


def test_empty_dependencies_env_is_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIM_DEPENDENCIES", "")
    assert ServiceConfig(_env_file=None).dependencies == []  # type: ignore[call-arg]
