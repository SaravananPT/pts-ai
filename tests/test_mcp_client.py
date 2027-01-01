"""Phase 15: agents consume telemetry through a real MCP client (no LLM, no network)."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest

from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.mcp_server import build_mcp_server
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.mcp_telemetry import McpTelemetrySource, McpToolError, mcp_telemetry
from opspilot_ai.tools.topology import default_topology

TOPO = default_topology()
CASE = next(c for c in build_split("dev") if c.incident_class == "known")


async def test_discovery_and_structured_metrics_over_protocol() -> None:
    async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(CASE))) as src:
        assert {"get_service_metrics", "get_service_logs", "get_runbook"} <= set(src.tools)
        m = await src.fetch_metrics("payment-service")
        direct = await FixtureTelemetry(CASE).fetch_metrics("payment-service")
        assert m == direct
        assert await src.fetch_logs("payment-service", 5) == await FixtureTelemetry(
            CASE
        ).fetch_logs("payment-service", 5)
        assert (await src.health("payment-service"))["status"] in ("ok", "unreachable")
        assert src.stats["get_service_metrics"].calls == 1


async def test_agent_diagnosis_identical_via_mcp() -> None:
    inc = Incident(incident_id=CASE.id, description=CASE.symptom_description())
    direct = await V1PlusLogRules(FixtureTelemetry(CASE), TOPO).investigate(inc)
    async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(CASE))) as src:
        via = await V1PlusLogRules(src, TOPO).investigate(inc)
        assert sum(s.calls for s in src.stats.values()) > 0  # really went over MCP
    assert direct.top_hypothesis == via.top_hypothesis


async def test_permission_allowlist_blocks_non_readonly_tools() -> None:
    async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(CASE))) as src:
        with pytest.raises(McpToolError, match="not permitted"):
            await src._call("restart_service", {"service": "payment-service"})


async def test_tool_errors_raise_not_silently_empty() -> None:
    async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(CASE))) as src:
        with pytest.raises(McpToolError, match="failed"):
            await src._call("get_service_metrics", {})  # missing required arg
        assert src.stats["get_service_metrics"].errors == 1


class _SlowClient:
    async def list_tools(self) -> Any:
        raise AssertionError("unused")

    async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        await asyncio.sleep(1)


async def test_timeout_raises_typed_error() -> None:
    src = McpTelemetrySource(_SlowClient(), timeout_s=0.05)
    with pytest.raises(McpToolError, match="timed out"):
        await src.fetch_metrics("payment-service")
    assert src.stats["get_service_metrics"].errors == 1


async def test_schema_drift_fails_discovery() -> None:
    from mcp.server.mcpserver import MCPServer

    drifted = MCPServer("drifted")

    @drifted.tool()
    async def get_service_metrics(name: str) -> dict[str, Any]:  # wrong param name
        return {}

    with pytest.raises(McpToolError):
        async with mcp_telemetry(drifted):
            pass


async def test_stdio_transport_subprocess() -> None:
    """A real MCP server process over stdio, serving an offline dataset case."""
    from mcp import StdioServerParameters

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "opspilot_ai.mcp_server", "--fixture-case", CASE.id],
    )
    async with mcp_telemetry(params, timeout_s=30) as src:
        m = await src.fetch_metrics("payment-service")
    assert m == await FixtureTelemetry(CASE).fetch_metrics("payment-service")
