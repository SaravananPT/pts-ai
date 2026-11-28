"""Tests for the MCP server (tool registration + invocation, no network)."""

from __future__ import annotations

from typing import Any

from opspilot_ai.mcp_server import build_mcp_server
from opspilot_ai.tools.telemetry import ServiceMetrics, TelemetryTool


class _FakeTelemetry(TelemetryTool):
    def __init__(self) -> None:
        super().__init__({"payment-service": "http://x"})

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return ServiceMetrics(service=service, total_requests=10, error_requests=2)


async def test_expected_tools_registered() -> None:
    server = build_mcp_server()
    names = {t.name for t in await server.list_tools()}
    assert {
        "list_services",
        "get_service_metrics",
        "get_service_health",
        "get_service_logs",
        "get_runbook",
    } <= names


async def test_get_runbook_tool_returns_runbook() -> None:
    server = build_mcp_server()
    result = await server.call_tool("get_runbook", {"fault_type": "latency", "query": "slow"})
    # MCP returns (content, structured) — assert the runbook id is present somewhere.
    assert "rb-latency" in str(result)


async def test_metrics_tool_uses_injected_telemetry() -> None:
    server = build_mcp_server(telemetry=_FakeTelemetry())
    result: Any = await server.call_tool("get_service_metrics", {"service": "payment-service"})
    assert "payment-service" in str(result)
