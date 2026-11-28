# ADR-0008: Expose investigation tools via an MCP server

- **Status:** Accepted
- **Date:** 2026-11-28
- **Phase:** 5b (enhancement)

## Problem

The investigation tools (telemetry, runbook lookup) are useful beyond this
codebase — any MCP-capable client (Claude Desktop, IDEs, other agents) should be
able to query the live environment. We want interoperability without coupling or
new running services.

## Decision

Ship a small **MCP server** (`opspilot_ai/mcp_server.py`, `mcp` SDK 2.x
`MCPServer`) over stdio that exposes the existing read-only tools:
`list_services`, `get_service_metrics`, `get_service_health`, `get_service_logs`,
`get_runbook`. It reuses the same `TelemetryTool` / `RunbookLibrary` the agents
use — no duplication.

## Alternatives considered

- **Only a REST API.** We have one (FastAPI). MCP adds *interoperability* with the
  agent/LLM-tool ecosystem that REST doesn't; both can coexist.
- **A2A / custom RPC.** Overkill; MCP is the emerging standard for tool exposure
  to LLM clients and needs no bespoke protocol.

## Trade-offs

- **For:** standard, interoperable tool exposure; **zero LLM cost** (read-only
  deterministic tools, no model calls); zero running services (stdio, launched on
  demand); reuses existing tools.
- **Against:** a new SDK dependency (`mcp`); stdio servers are awkward to
  integration-test (mitigated by unit-testing tool registration + invocation).

## Failure behavior

The server is launched on demand by a client; if the simulation isn't running,
tool calls return the telemetry layer's normal "unreachable" signal rather than
crashing. No persistent process, no RAM cost when idle.

## How we measure effectiveness

Unit tests assert the expected tools are registered and invocable
(`list_tools`, `call_tool`). A client can connect via `make mcp` and call the
tools against the live sim.
