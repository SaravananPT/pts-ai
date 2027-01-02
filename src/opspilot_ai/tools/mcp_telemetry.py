"""Telemetry over the MCP protocol: a real MCP *client* used by the agents (Phase 15).

Before Phase 15 the MCP server (``mcp_server.py``) existed, but no agent consumed
it. Tests called ``server.call_tool()`` in-process, bypassing the protocol. This
module is the missing client side. ``McpTelemetrySource`` implements the same
interface the architectures already use (``fetch_metrics``, ``fetch_logs``,
``health``), so any architecture (V1 to V5e, routers) can get its evidence
**through MCP** without code changes:

    direct Python call  architecture → TelemetryTool.fetch_metrics()
    MCP tool call       architecture → McpTelemetrySource → MCP client
                        → JSON-RPC (stdio / HTTP / in-memory) → MCP server → TelemetryTool
    A2A delegation      orchestrator → remote *agent* (reasons with an LLM) → artifact

MCP is tools-and-data access; A2A is delegating a task to another agent.

Client-side guarantees:

* **Discovery and schema check on connect.** Every required tool must exist with
  the expected input parameters, or connection fails (no silent drift).
* **Permission allowlist.** Only read-only diagnostic tools can be called through
  this client. A server that also exposed e.g. ``restart_service`` could not be
  reached from an agent through it.
* **Structured responses validated** against the same Pydantic models as the
  direct path (``ServiceMetrics``).
* **Timeouts** per call; **errors** (``is_error``, invalid structure) raise
  ``McpToolError``, never a silent empty result.
* **Per-tool accounting** (calls, errors, latency) for overhead measurement.

Authentication: the stdio and in-memory transports are local; there is nothing to
authenticate. A remote (HTTP) MCP server would need OAuth per the MCP auth spec.
Not built here (documented limitation).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from opspilot_ai.tools.telemetry import ServiceMetrics

READ_ONLY_TOOLS = frozenset(
    {
        "list_services",
        "get_service_metrics",
        "get_service_health",
        "get_service_logs",
        "get_runbook",
    }
)
# Required tool -> required input parameters (checked at discovery).
REQUIRED_SCHEMA: dict[str, set[str]] = {
    "get_service_metrics": {"service"},
    "get_service_logs": {"service", "limit"},
    "get_service_health": {"service"},
}


class McpToolError(Exception):
    pass


@dataclass
class ToolStats:
    calls: int = 0
    errors: int = 0
    total_s: float = 0.0
    latencies_s: list[float] = field(default_factory=list)


class McpTelemetrySource:
    """A TelemetrySource whose every read is an MCP ``tools/call``."""

    def __init__(
        self,
        client: Any,
        *,
        timeout_s: float = 10.0,
        allowed_tools: frozenset[str] = READ_ONLY_TOOLS,
    ) -> None:
        self._client = client
        self._timeout = timeout_s
        self._allowed = allowed_tools
        self._fresh = False
        self.tools: dict[str, dict[str, Any]] = {}
        self.stats: dict[str, ToolStats] = {}

    async def discover(self) -> list[str]:
        listed = await self._client.list_tools()
        self.tools = {t.name: (t.input_schema or {}) for t in listed.tools}
        for name, params in REQUIRED_SCHEMA.items():
            if name not in self.tools:
                raise McpToolError(f"MCP server lacks required tool {name!r}")
            props = set((self.tools[name].get("properties") or {}).keys())
            if not params <= props:
                raise McpToolError(f"tool {name!r} schema missing params {params - props}")
        return sorted(self.tools)

    async def _call(self, tool: str, args: dict[str, Any]) -> Any:
        if tool not in self._allowed:
            raise McpToolError(f"tool {tool!r} is not permitted for agents (read-only allowlist)")
        st = self.stats.setdefault(tool, ToolStats())
        st.calls += 1
        t0 = time.perf_counter()
        try:
            result = await asyncio.wait_for(self._client.call_tool(tool, args), self._timeout)
        except TimeoutError as exc:
            st.errors += 1
            raise McpToolError(f"{tool} timed out after {self._timeout}s") from exc
        finally:
            dt = time.perf_counter() - t0
            st.total_s += dt
            st.latencies_s.append(dt)
        if result.is_error:
            st.errors += 1
            text = " ".join(getattr(c, "text", "") for c in result.content)[:200]
            raise McpToolError(f"{tool} failed: {text}")
        return result.structured_content

    def refresh(self) -> None:
        schema = self.tools.get("get_service_metrics", {})
        self._fresh = "fresh" in (schema.get("properties") or {})  # older servers lack it

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        args: dict[str, Any] = {"service": service}
        if self._fresh:
            args["fresh"], self._fresh = True, False
        data = await self._call("get_service_metrics", args)
        try:
            return ServiceMetrics.model_validate(data)
        except Exception as exc:
            self.stats["get_service_metrics"].errors += 1
            raise McpToolError("get_service_metrics returned an invalid structure") from exc

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
        data = await self._call("get_service_logs", {"service": service, "limit": limit})
        rows = data.get("result") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise McpToolError("get_service_logs returned an invalid structure")
        return [r for r in rows if isinstance(r, dict)]

    async def health(self, service: str) -> dict[str, Any]:
        data = await self._call("get_service_health", {"service": service})
        return dict(data) if isinstance(data, dict) else {}


@asynccontextmanager
async def mcp_telemetry(
    server: Any, *, timeout_s: float = 10.0
) -> AsyncIterator[McpTelemetrySource]:
    """Connect an MCP client to ``server``: an ``MCPServer`` (in-memory, full
    JSON-RPC), ``StdioServerParameters`` (subprocess) or a URL (streamable HTTP).
    Discovers and checks tools before yielding."""
    from mcp import Client

    try:
        async with Client(server, read_timeout_seconds=timeout_s) as client:
            source = McpTelemetrySource(client, timeout_s=timeout_s)
            await source.discover()
            yield source
    except BaseExceptionGroup as group:
        # The SDK runs the session in an anyio task group, which wraps any error
        # (ours or the caller's) in an ExceptionGroup. Re-raise a single leaf as
        # itself so callers can catch McpToolError (or their own error) normally.
        leaf = _single_leaf(group)
        if leaf is None:
            raise
        raise leaf from None


def _single_leaf(group: BaseExceptionGroup[BaseException]) -> BaseException | None:
    current: BaseException = group
    while isinstance(current, BaseExceptionGroup):
        if len(current.exceptions) != 1:
            return None
        current = current.exceptions[0]
    return current
