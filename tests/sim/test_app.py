"""Tests for the service app via FastAPI TestClient (no Docker, no network).

A leaf service (no dependencies) is used so requests never leave the process.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opspilot_sim.app import create_app
from opspilot_sim.config import ServiceConfig


@pytest.fixture
def client() -> TestClient:
    cfg = ServiceConfig(
        service_name="payment-service",
        port=8082,
        business_path="/payments",
        dependencies=[],
    )
    return TestClient(create_app(cfg))


def test_health_and_ready(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/ready").json()["status"] == "ready"


def test_metrics_exposed(client: TestClient) -> None:
    body = client.get("/metrics").text
    assert "sim_http_requests_total" in body


def test_business_ok_without_dependencies(client: TestClient) -> None:
    resp = client.post("/payments")
    assert resp.status_code == 200
    assert resp.json() == {"service": "payment-service", "status": "ok", "downstream": []}


def test_trace_id_propagates_to_response(client: TestClient) -> None:
    resp = client.post("/payments", headers={"x-trace-id": "abc123"})
    assert resp.headers["x-trace-id"] == "abc123"


def test_injected_error_returns_503(client: TestClient) -> None:
    client.post("/_control/fault", json={"type": "error", "error_rate": 1.0})
    resp = client.post("/payments")
    assert resp.status_code == 503
    assert resp.json()["error"] == "injected_error"


def test_clear_fault_restores_health(client: TestClient) -> None:
    client.post("/_control/fault", json={"type": "error", "error_rate": 1.0})
    assert client.post("/payments").status_code == 503
    client.delete("/_control/fault")
    assert client.post("/payments").status_code == 200


def test_list_faults(client: TestClient) -> None:
    client.post("/_control/fault", json={"type": "latency", "latency_ms": 5})
    listed = client.get("/_control/fault").json()
    assert listed["service"] == "payment-service"
    assert listed["faults"][0]["type"] == "latency"
