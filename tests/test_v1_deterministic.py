"""Tests for the V1 deterministic root-cause engine (no network)."""

from __future__ import annotations

import pytest

from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


class FakeTelemetry:
    """A TelemetrySource returning preset metrics (DI seam)."""

    def __init__(self, metrics: dict[str, ServiceMetrics]) -> None:
        self._metrics = metrics

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]


def _incident() -> Incident:
    return Incident(incident_id="t", description="test", affected_services=["api-gateway"])


async def test_latency_cascade_blames_slow_leaf_via_upstream_timeout() -> None:
    # Realistic: payment's slow request is cancelled at order's 3s timeout, so
    # payment records NO local symptom. The only signal is order's timeout to it.
    metrics = {
        "api-gateway": ServiceMetrics(
            service="api-gateway",
            total_requests=20,
            error_requests=20,
            avg_latency_s=3.4,
            dependency_failures={"order-service": {"5xx": 20}},
        ),
        "order-service": ServiceMetrics(
            service="order-service",
            total_requests=20,
            error_requests=20,
            avg_latency_s=3.0,
            dependency_failures={"payment-service": {"timeout": 20}},
        ),
        "payment-service": ServiceMetrics(
            service="payment-service",
            total_requests=0,
            error_requests=0,
            avg_latency_s=0.0,
            dependency_failures={},
        ),
    }
    v1 = V1Deterministic(FakeTelemetry(metrics), default_topology())
    diag = await v1.investigate(_incident())
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    assert top.fault_type == "latency"
    assert diag.tool_calls == 3
    assert diag.llm_calls == 0


async def test_error_spike_blames_order_not_the_healthy_leaf() -> None:
    metrics = {
        "api-gateway": ServiceMetrics(
            service="api-gateway",
            total_requests=20,
            error_requests=20,
            avg_latency_s=0.02,
            dependency_failures={"order-service": {"5xx": 20}},
        ),
        "order-service": ServiceMetrics(
            service="order-service",
            total_requests=20,
            error_requests=20,
            avg_latency_s=0.01,
            dependency_failures={},
        ),
        "payment-service": ServiceMetrics(
            service="payment-service",
            total_requests=0,
            error_requests=0,
            avg_latency_s=0.0,
            dependency_failures={},
        ),
    }
    v1 = V1Deterministic(FakeTelemetry(metrics), default_topology())
    diag = await v1.investigate(_incident())
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "order-service"
    assert top.fault_type == "error"


async def test_crash_unreachable_service_is_detected() -> None:
    # order-service crashed: gateway sees a connection error, order is unreachable.
    metrics = {
        "api-gateway": ServiceMetrics(
            service="api-gateway",
            total_requests=10,
            error_requests=10,
            dependency_failures={"order-service": {"conn_error": 10}},
        ),
        "order-service": ServiceMetrics(service="order-service", reachable=False),
        "payment-service": ServiceMetrics(service="payment-service"),
    }
    v1 = V1Deterministic(FakeTelemetry(metrics), default_topology())
    diag = await v1.investigate(_incident())
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "order-service"
    assert top.fault_type == "crash"


async def test_healthy_system_yields_no_hypothesis() -> None:
    healthy = {
        name: ServiceMetrics(service=name, total_requests=20, error_requests=0, avg_latency_s=0.05)
        for name in default_topology().names()
    }
    v1 = V1Deterministic(FakeTelemetry(healthy), default_topology())
    diag = await v1.investigate(_incident())
    assert diag.hypotheses == []
    assert diag.recommended_remediation is None


@pytest.mark.parametrize(
    ("fault", "svc"),
    [("latency", "payment-service"), ("error", "order-service")],
)
async def test_remediation_names_the_root_service(fault: str, svc: str) -> None:
    metrics = {
        "api-gateway": ServiceMetrics(
            service="api-gateway",
            total_requests=20,
            error_requests=20,
            dependency_failures={"order-service": {"5xx": 20}},
        ),
        "order-service": ServiceMetrics(
            service="order-service",
            total_requests=20,
            error_requests=20 if fault == "error" else 0,
            avg_latency_s=0.01,
            dependency_failures={} if fault == "error" else {"payment-service": {"timeout": 20}},
        ),
        "payment-service": ServiceMetrics(
            service="payment-service",
            total_requests=20,
            error_requests=0,
            avg_latency_s=4.0 if fault == "latency" else 0.02,
        ),
    }
    v1 = V1Deterministic(FakeTelemetry(metrics), default_topology())
    diag = await v1.investigate(_incident())
    assert diag.recommended_remediation is not None
    assert svc in diag.recommended_remediation
