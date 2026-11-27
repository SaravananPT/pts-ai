"""Tests for Prometheus metrics parsing (the tool's core logic)."""

from __future__ import annotations

from opspilot_ai.tools.telemetry import TelemetryTool

SAMPLE = """\
# HELP sim_http_requests_total Total HTTP requests handled.
# TYPE sim_http_requests_total counter
sim_http_requests_total{method="POST",path="/orders",service="order-service",status="200"} 5.0
sim_http_requests_total{method="POST",path="/orders",service="order-service",status="502"} 15.0
sim_http_requests_total{method="GET",path="/health",service="order-service",status="200"} 99.0
# HELP sim_http_request_duration_seconds HTTP request latency.
# TYPE sim_http_request_duration_seconds histogram
sim_http_request_duration_seconds_sum{path="/orders",service="order-service"} 40.0
sim_http_request_duration_seconds_count{path="/orders",service="order-service"} 20.0
sim_http_request_duration_seconds_sum{path="/health",service="order-service"} 1.0
sim_http_request_duration_seconds_count{path="/health",service="order-service"} 99.0
# HELP sim_dependency_requests_total Calls to downstream dependencies.
# TYPE sim_dependency_requests_total counter
sim_dependency_requests_total{service="order-service",dependency="payment-service",outcome="ok"} 2.0
sim_dependency_requests_total{service="order-service",dependency="payment-service",outcome="timeout"} 15.0
# HELP sim_active_faults Active injected faults (ANSWER KEY — must be ignored).
# TYPE sim_active_faults gauge
sim_active_faults{service="order-service",fault_type="latency"} 1.0
"""


def test_parse_excludes_infra_paths_and_answer_key() -> None:
    m = TelemetryTool._parse_metrics("order-service", SAMPLE)
    # /health excluded -> only the 20 business requests count.
    assert m.total_requests == 20
    assert m.error_requests == 15
    assert m.error_rate == 0.75
    # avg latency from business path only: 40s / 20 = 2.0s (health excluded).
    assert m.avg_latency_s == 2.0


def test_parse_dependency_failures() -> None:
    m = TelemetryTool._parse_metrics("order-service", SAMPLE)
    assert m.dependency_failures == {"payment-service": {"timeout": 15}}
    assert m.failing_dep_totals() == {"payment-service": 15}
    assert m.dominant_outcome("payment-service") == "timeout"


def test_active_faults_never_leaks_into_metrics() -> None:
    # The gauge exists in the text but must not influence the parsed view.
    m = TelemetryTool._parse_metrics("order-service", SAMPLE)
    dumped = m.model_dump()
    assert "active_faults" not in str(dumped)
    assert "fault" not in dumped
