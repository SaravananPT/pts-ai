"""MCP server exposing OpsPilot's investigation tools over the Model Context
Protocol, so any MCP client (Claude Desktop, IDEs, other agents) can query the
live environment.

Zero LLM cost: these are the same deterministic, read-only tools the agents use
(telemetry over HTTP + runbook lookup) — no model calls here. Run over stdio:

    python -m opspilot_ai.mcp_server      # (or: make mcp)
"""

from __future__ import annotations

from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer

from opspilot_ai.guardrails.redaction import redact_value
from opspilot_ai.knowledge.runbooks import default_runbooks
from opspilot_ai.tools.telemetry import TelemetryTool
from opspilot_ai.tools.topology import Topology, configured_topology


class TelemetryBackend(Protocol):
    """What the MCP server needs: the live TelemetryTool or an offline fixture."""

    async def fetch_metrics(self, service: str) -> Any: ...
    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]: ...
    async def health(self, service: str) -> dict[str, Any]: ...


def build_mcp_server(
    telemetry: TelemetryBackend | None = None, topology: Topology | None = None
) -> MCPServer:
    topology = topology or configured_topology()
    backend: TelemetryBackend = telemetry or TelemetryTool(topology.endpoints())
    runbooks = default_runbooks()
    server = MCPServer("opspilot")

    @server.tool()
    async def list_services() -> list[str]:
        """List the services in the environment."""
        return topology.names()

    @server.tool()
    async def get_service_metrics(service: str, fresh: bool = False) -> dict[str, Any]:
        """Error rate, latency, and dependency-failure outcomes for a service.
        ``fresh`` measures again instead of reusing a reading from the last seconds."""
        refresh = getattr(backend, "refresh", None)
        if fresh and refresh is not None:
            refresh()
        metrics: dict[str, Any] = (await backend.fetch_metrics(service)).model_dump()
        return metrics

    @server.tool()
    async def get_service_health(service: str) -> dict[str, Any]:
        """Health status of a service."""
        return await backend.health(service)

    @server.tool()
    async def get_service_logs(service: str, limit: int = 40) -> list[dict[str, Any]]:
        """Recent structured log lines for a service."""
        return [redact_value(e) for e in await backend.fetch_logs(service, limit)]

    @server.tool()
    async def get_runbook(fault_type: str, query: str = "") -> dict[str, Any]:
        """Retrieve the most relevant operational runbook for a fault type."""
        rb = runbooks.retrieve(fault_type, query)
        return rb.model_dump() if rb else {"found": False}

    return server


def main() -> None:
    """``python -m opspilot_ai.mcp_server`` serves live telemetry over stdio.
    ``--fixture-case <id>`` serves an offline dataset case instead (no simulation),
    for demos and for testing the stdio transport."""
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--fixture-case", default=None)
    args = p.parse_args()
    telemetry: Any = None
    if args.fixture_case:
        from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
        from opspilot_ai.evaluation.split_catalog import SPLITS, build_split

        case = next(c for s in SPLITS for c in build_split(s) if c.id == args.fixture_case)
        telemetry = FixtureTelemetry(case)
    build_mcp_server(telemetry=telemetry).run()


if __name__ == "__main__":
    main()
