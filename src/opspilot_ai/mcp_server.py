"""MCP server exposing OpsPilot's investigation tools over the Model Context
Protocol, so any MCP client (Claude Desktop, IDEs, other agents) can query the
live environment.

Zero LLM cost: these are the same deterministic, read-only tools the agents use
(telemetry over HTTP + runbook lookup) — no model calls here. Run over stdio:

    python -m opspilot_ai.mcp_server      # (or: make mcp)
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from opspilot_ai.knowledge.runbooks import default_runbooks
from opspilot_ai.tools.telemetry import TelemetryTool
from opspilot_ai.tools.topology import Topology, default_topology


def build_mcp_server(
    telemetry: TelemetryTool | None = None, topology: Topology | None = None
) -> MCPServer:
    topology = topology or default_topology()
    telemetry = telemetry or TelemetryTool(topology.endpoints())
    runbooks = default_runbooks()
    server = MCPServer("opspilot")

    @server.tool()
    async def list_services() -> list[str]:
        """List the services in the environment."""
        return topology.names()

    @server.tool()
    async def get_service_metrics(service: str) -> dict[str, Any]:
        """Error rate, latency, and dependency-failure outcomes for a service."""
        return (await telemetry.fetch_metrics(service)).model_dump()

    @server.tool()
    async def get_service_health(service: str) -> dict[str, Any]:
        """Health status of a service."""
        return await telemetry.health(service)

    @server.tool()
    async def get_service_logs(service: str, limit: int = 40) -> list[dict[str, Any]]:
        """Recent structured log lines for a service."""
        return await telemetry.fetch_logs(service, limit)

    @server.tool()
    async def get_runbook(fault_type: str, query: str = "") -> dict[str, Any]:
        """Retrieve the most relevant operational runbook for a fault type."""
        rb = runbooks.retrieve(fault_type, query)
        return rb.model_dump() if rb else {"found": False}

    return server


def main() -> None:
    build_mcp_server().run()


if __name__ == "__main__":
    main()
