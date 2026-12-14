# 5. MCP client and server. Status: implemented (in-memory and stdio transports); HTTP transport is wired but untested

**Problem.** The audit found an MCP *server* that nothing consumed. Claiming
"MCP integration" for a server with no client would be false.

## Source

- `mcp_server.py::build_mcp_server(telemetry, topology)`: 5 tools
  (`list_services`, `get_service_metrics`, `get_service_health`,
  `get_service_logs`, `get_runbook`). Its backend is the `TelemetryBackend`
  Protocol (live or fixture). The CLI takes `--fixture-case`.
- `tools/mcp_telemetry.py`:
  - `McpTelemetrySource(client, timeout_s, allowed_tools=READ_ONLY_TOOLS)` with
    `discover()`, which checks `REQUIRED_SCHEMA` (schema drift fails closed), and
    `fetch_metrics`, `fetch_logs`, `health`;
  - per-tool `ToolStats`;
  - the `mcp_telemetry(server)` context manager.
- It implements the same `TelemetrySource` interface as the direct tool, so any
  architecture can run over MCP unchanged.

## Real input → intermediate → output (`examples.json`, case p15-dev-018)

1. **Discovery.** Tools found: `get_runbook, get_service_health,
   get_service_logs, get_service_metrics, list_services`. Their input schemas
   are checked against `REQUIRED_SCHEMA`.
2. **Invocation** of `get_service_metrics(service="payment-service")` over
   JSON-RPC returns structured content, validated into `ServiceMetrics`:
   `{"service": "payment-service", "reachable": true, "total_requests": 100,
   "error_requests": 36, "avg_latency_s": 5.937, ...}`.
3. `get_service_logs(payment-service, 3)` →
   `[{"level": "error", "message": "HikariPool-1 timeout acquiring connection after 3000ms"}, ...]`.

## Internal working

The client connects through an `mcp.Client` (in-memory, stdio subprocess or
URL), lists the tools, and checks the allowlist and schemas. Each call is
wrapped in a timeout. An `is_error` result becomes a typed `McpToolError`.
Single-error `ExceptionGroup`s raised by the SDK's task groups are unwrapped,
so callers see the real error.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `allowed_tools` | `READ_ONLY_TOOLS` (no action tools) | Architecture (security) hyperparameter |
| `timeout_s` | 10 s | Inference/API (tool) configuration |
| Transport | in-memory / stdio / URL | Operational configuration |

## Design decisions and alternatives

- **Direct, MCP and A2A are different things.** Direct is a function call. MCP
  is the *tool* protocol (agent ↔ tool). A2A is the *agent* protocol
  (agent ↔ agent). OpsPilot uses MCP for read-only telemetry tools and A2A for
  delegating to specialists.
- **Read-only allowlist.** Remediation never goes through MCP. Execution stays
  behind the HITL workflow, so a prompt-injected agent can't call a "restart" tool.

## Evaluation (`mcp_eval.json`, CI gate `mcp_eval --check`)

- **216/216 identical diagnoses** (V1 and V1+ × 54 dev + 54 held-out cases),
  direct vs over MCP, with 0 tool errors.
- Overhead: about 0.17 ms p50 per tool call and about 1.4 ms per diagnosis
  (in-memory transport, so serialization only). Timings are machine-dependent
  and **not** gated.
- 7 tests: discovery, schema drift, allowlist, typed errors, timeout, stdio.

## Edge cases

- The server drops a tool or changes a schema → `discover()` fails closed.
- A tool raises → `McpToolError`, never empty data.
- Slow tool → a timeout error.

## Interview Q&A

- **Why does MCP not change the diagnoses?** It's a transport for the same data.
  The equivalence test is the proof that the wiring is faithful. Overhead is the
  only expected difference.
- **When would you use MCP in production?** When tools are owned by other teams
  or vendors: a standard discovery and schema contract instead of SDK coupling.
