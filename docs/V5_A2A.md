# V5 — Distributed Multi-Agent Architecture over the A2A Protocol

V5 keeps V4's investigation *reasoning* but changes the *transport*: the two
specialists run as **independent A2A servers** the orchestrator discovers and
delegates to over the official [Agent-to-Agent protocol](https://a2a-protocol.org/)
(`a2a-sdk==1.4.0`, Protocol 1.0, JSONRPC-over-HTTP). The point is **not** higher
accuracy (measured, not assumed) — it is production agent **interoperability,
independent deployment, concurrent distributed execution and fault isolation**.

## Architecture

```mermaid
flowchart TD
    subgraph Host["Orchestrator process (host) — A2A client"]
      S[supervisor] --> T[telemetry_agent node]
      S --> D[dependency_agent node]
      T --> RCA[root_cause node · local · V4 prompt]
      D --> RCA
      RCA --> C[critic node · local · V4 prompt]
      C -->|valid| END1([done])
      C -->|invalid & budget left| RE[collect_evidence] --> RCA
    end
    T -. A2A JSONRPC .-> TA
    D -. A2A JSONRPC .-> DA
    subgraph Containers["Independent A2A servers (Docker)"]
      TA[["telemetry-agent :41241\nAgentCard + skill"]]
      DA[["dependency-agent :41242\nAgentCard + skill"]]
    end
    TA --> G[(Gemini via LiteLLM)]
    DA --> G
```

The orchestrator collects evidence locally (deterministic metrics+logs), then
**delegates the analysis** to the remote specialists concurrently; RCA + critic
stay local and reuse V4's exact prompts/schemas so V4 and V5 are an apples-to-apples
comparison that differs only in specialist transport.

## A2A communication sequence

```mermaid
sequenceDiagram
    participant O as Orchestrator (client)
    participant A as telemetry-agent (A2A server)
    participant L as Gemini
    O->>A: GET /.well-known/agent-card.json  (discovery)
    A-->>O: AgentCard {skills, interfaces, capabilities}
    O->>A: message/send  Message(parts=[evidence JSON], context_id)
    A-->>O: Task(status=SUBMITTED)
    A-->>O: status_update(WORKING)
    A->>L: structured_call (V4 telemetry prompt)
    L-->>A: findings
    A-->>O: artifact_update(name="findings", parts=[SpecialistResult JSON], last_chunk)
    A-->>O: status_update(COMPLETED)
    O->>O: parse artifact → finding → RCA → critic
```

## Agent Card discovery
Each server publishes a card at `/.well-known/agent-card.json` describing its
`name`, `skills` (`analyze_telemetry` / `analyze_dependencies`), `capabilities`
(`streaming=true`) and a JSONRPC `AgentInterface` URL. The client
(`A2ACardResolver.get_agent_card`) fetches it and **dials the URL in the card**,
not the discovery URL — so the card must advertise a client-reachable address
(`OPSPILOT_A2A__ADVERTISE_HOST`, 127.0.0.1 for a host-side orchestrator reaching a
published container port).

## Task lifecycle
`SUBMITTED → WORKING → COMPLETED` (or `FAILED`). The server drives it via
`TaskUpdater` (`start_work` → `add_artifact` → `complete`); a malformed request or
an analysis error → `failed()` (never a silent empty success). The client streams
status + artifact events and parses the `findings` artifact.

## A2A context_id vs LangGraph thread_id
| ID | Scope | Set by | Value here |
|---|---|---|---|
| `incident_id` | one incident | benchmark/runner | `INC-…` |
| LangGraph `thread_id` | one orchestrator run (checkpoint key) | orchestrator | = `incident_id` |
| A2A `context_id` | one remote conversation with a specialist | orchestrator → message | `a2a-{incident_id}` |
| A2A `task_id` | one delegated unit of work | SDK/server | per message |

All three are correlated (`thread_id == incident_id`, `context_id == a2a-{incident_id}`)
so a single incident is traceable across the orchestrator's durable state and both
remote agents.

## A2A vs MCP vs function calling
| | Function calling | MCP | **A2A** |
|---|---|---|---|
| Couples | model ↔ its own tools | agent ↔ tools/resources | **agent ↔ agent** |
| Granularity | a function | a tool/resource | an autonomous peer with its own skills + task lifecycle |
| Discovery | hardcoded schema | server lists tools | **Agent Card** (skills, interfaces, auth) |
| State | stateless call | per-tool | **tasks** with status + artifacts |
| In this repo | V2's `submit_diagnosis` | `mcp_server.py` (tools over MCP) | **V5** specialists as peers |

They compose: an A2A agent can itself use MCP tools and function calling. A2A is
for *inter-agent* delegation across process/ownership boundaries; MCP is for an
agent to reach *tools*.

## V4 vs V5
| | V4 (LangGraph, in-process) | V5 (A2A, distributed) |
|---|---|---|
| Specialists | in-process graph nodes, shared state | **independent A2A server containers** |
| Reasoning/prompts | — | **identical (reused)** |
| Concurrency | async fan-out in one process | concurrent **remote** delegation |
| Failure domain | one process (a bug fails all) | **isolated** (one agent down ≠ all down) |
| Deploy/scale/own | monolithic | each agent independently deployable/ownable |
| Overhead | function-call | network round-trip + (de)serialization |
| Comparison | baseline | V5 = V4 + A2A transport (measured) |

## Deployment & execution
```bash
make a2a-up          # build + start telemetry-agent (:41241) & dependency-agent (:41242)
make a2a-smoke       # discover both cards + delegate a task to each concurrently (2 LLM calls)
make bench ARCH=v5 SUITE=production --resume   # benchmark V5 (needs agents up); resumable
make a2a-down
```
The 3-service simulation is **unchanged** and not needed for the offline
`production` suite — only the 2 agent containers are. ~600 MB total; 8 GB M1-safe.

## Failure recovery
- **Connect/transport error** → bounded exponential-backoff retry (`OPSPILOT_A2A__MAX_RETRIES`).
- **Timeout** → `A2ATimeoutError` after `request_timeout` (per-attempt).
- **Remote down / give-up** → `A2AUnavailableError`.
- **Task FAILED / unparseable artifact** → `A2AProtocolError` (not retried).
- **Any of the above in a specialist** → the orchestrator proceeds with reduced
  evidence, records the failure (`a2a_failures`), and the diagnosis is **forced
  out of VALIDATED** — a communication failure can never yield an actionable,
  "validated" result. The deterministic remediation gate still requires evidence
  corroboration, so no unsafe action can follow a degraded diagnosis.

## Security
- **Auth:** bearer token (`OPSPILOT_A2A__API_KEY`, `SecretStr`, never logged) required
  on A2A invocation paths; the public Agent Card stays unauthenticated (discovery).
- **Untrusted outputs:** remote findings are schema-validated into the V4 models;
  the telemetry/logs they analyze are treated as untrusted (prompt-injection
  defense inherited from V4), and the deterministic validator downstream is the
  real safety gate. The LLM never authorizes remediation.
- **Least exposure:** ports bind 127.0.0.1 only; no gRPC/push-notifications.
- **Production note:** for real cross-org A2A use mTLS + a real IdP (OAuth/OIDC) and
  per-skill authorization; the bearer scheme here is a local-dev stand-in.

## Benchmark
V5 is in the registry (`ARCH=v5`) and the evaluation CLI; it reports the full
metric set plus **A2A transport metrics** (communication overhead, remote failure
rate, task completion, retries, timeouts — see `report.py`). The live V5-vs-V4
comparison on the `production` suite is **gated on approval + Gemini quota** (it is
resumable via the live store). No A2A results are claimed until measured; the
expected finding is that A2A adds **latency/overhead without accuracy gain** (same
reasoning as V4) — its value is interoperability and fault isolation, which the
reliability tests demonstrate, not accuracy.

## Interview framing
- "A2A is to agents what MCP is to tools: a standard so an agent can discover and
  delegate to another agent it didn't author." V5 shows it on a real incident flow.
- The honest thesis holds: distribution buys **operational** properties
  (independent deploy/scale/ownership, fault isolation, standard interop), not
  smarter diagnoses — and we measure the overhead rather than hand-wave it.
- Safety is preserved end-to-end: a dropped A2A call degrades to a non-actionable
  diagnosis; it never silently "succeeds."

## Verification status (honest)
- **Authoritative:** 12 automated tests (`tests/test_a2a_specialists.py`,
  `tests/test_a2a_integration.py`) — the integration tests run a **real uvicorn
  A2A server on 127.0.0.1** and exercise the full client/server + V5 orchestrator
  over real TCP (card discovery, concurrent tasks, artifacts, auth,
  invalid/timeout/remote-down, and "a comms failure is never a VALIDATED
  success"), with a mocked LLM. These pass in `make check`.
- **Containerized (`make a2a-up`):** the image builds; both agents start, serve
  their Agent Cards (`GET /.well-known/agent-card.json → 200`) and **accept A2A
  JSONRPC tasks** (`POST /a2a/jsonrpc → 200`) — cross-container A2A communication
  is confirmed at the protocol layer. **Known issue:** the uvicorn PID-1 process
  self-exits (clean exit 0, no traceback) on a ~10 s cycle under the slim image,
  which currently prevents the *in-container live-Gemini* specialist call from
  completing (the stream is cut mid-response). `init: true` and disabling OTel
  reduced but did not eliminate it. Root cause looks like a uvicorn/base-image/
  a2a-sdk interaction, not an A2A-protocol defect — tracked as follow-up. Until
  resolved, run V5's live benchmark with the orchestrator and specialists
  **in-process** (the integration-test path) or debug the container lifecycle.

## Limitations
- RCA + critic are local (2 remote specialists, not 4) — a deliberate scope for the
  8 GB M1; the distributed properties are demonstrated on the specialist fan-out.
- Single snapshot of evidence per delegation; no push notifications/streaming
  partials consumed beyond the final artifact.
- Bearer auth, not mTLS/OIDC (local dev). Documented above.
- Containerized live smoke: see "Verification status" — protocol verified; the
  in-container process lifecycle under the slim image is a known follow-up.
