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
OPSPILOT_LLM__PROVIDER=mock A2A_AGENT_RPM=0 make a2a-up   # offline: no network, $0
uv run python scripts/a2a_soak.py --sequential 100 --concurrent 20   # reliability soak
make a2a-smoke       # discover both cards + delegate a task to each concurrently (2 LLM calls)
make bench ARCH=v5 SUITE=production --resume   # benchmark V5 (needs agents up); resumable
make a2a-down
```
The 3-service simulation is **unchanged** and not needed for the offline
`production` suite — only the 2 agent containers are. Measured: ~290 MiB idle per agent (~600 MiB total) with a 512 MiB cap each, which is safe on an 8 GB M1.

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
- **Service auth (Phase 15, `a2a/auth.py`, PyJWT):** when
  `OPSPILOT_A2A__JWT_SECRET` is set, the orchestrator mints a **fresh HS256 JWT per
  call** and each agent verifies it: algorithm allowlist (`HS256` only; `none`,
  RSA/EC, HS512 rejected), signature, `iss`, `aud` = the agent's identity (a token
  for the telemetry agent is useless at the dependency agent), `exp`/`nbf`/`iat`
  with 5 s leeway, a maximum lifetime of 300 s, `scope` = the skill id (403 if
  not granted), and a `jti` replay cache (bounded, fails closed). Secrets shorter
  than 32 bytes fail at startup. Error responses carry a reason but never the token.
- **Legacy bearer** (`OPSPILOT_A2A__API_KEY`) is still supported when no JWT
  secret is set; the comparison is now constant-time (`hmac.compare_digest`).
  Once a JWT secret is set, the static key is **not** accepted.
- **Agent Card trust (origin pinning):** the client fetches the public card
  **without credentials**, then checks that the card names the expected agent and
  that its JSONRPC interface has the same scheme, host and port as the configured
  URL. Only then does a credential leave the process. Before Phase 15, the bearer
  token went to whatever URL the card advertised, so a spoofed card could
  harvest it.
- **Untrusted outputs:** remote findings are schema-validated, and the telemetry and
  logs they analyze are treated as untrusted. The deterministic evidence gate and
  validator downstream are the real safety gates; the LLM never authorizes
  remediation.
- **Least exposure:** ports bind 127.0.0.1 only; the image runs as non-root uid
  10001; the containers receive an explicit env allowlist instead of the whole `.env`.
- **Not built here:** an IdP, asymmetric keys/JWKS, key rotation and mTLS. These
  are needed across real trust boundaries; the verification rules stay the same.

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
- **Automated:** `tests/test_a2a_specialists.py`, `tests/test_a2a_integration.py`
  and `tests/test_a2a_auth.py` (22 auth tests, including forged tokens over real TCP)
  run a real uvicorn A2A server on 127.0.0.1 with a mocked LLM. They pass in `make check`.
- **Container lifecycle: root cause found and fixed (Phase 15).** The earlier
  "uvicorn self-exits with code 0" diagnosis was wrong. Reproduced under Colima:
  - At the old `mem_limit: 320m`, the specialist idles at 276–283 MiB, because
    `import litellm` alone is ~210 MiB RSS (measured in the image).
  - The first A2A task pushed it over the limit. `docker inspect` showed
    **`ExitCode 137, OOMKilled=true`**.
  - `restart: unless-stopped` restarted it at once, and the restarted
    container's state read `ExitCode 0`. That masked the kill and was misread as a
    clean exit. Each task attempt killed the container again, cutting the
    stream mid-response.
- **Fix:**
  - `mem_limit: 512m`, set from a measured peak of 290–301 MiB.
  - `restart: "no"`, so failures stay visible.
  - Dependencies installed from `uv.lock`. The old `pip install .` image had
    drifted to litellm 1.113.4, langgraph 1.3.3 and a2a-sdk 1.4.1, while tests ran
    1.111.0, 1.2.24 and 1.4.0.
  - Non-root user; no remote LiteLLM cost-map fetch at start; bounded graceful
    shutdown.
  - compose now builds the image once, not once per service.
- **Measured after the fix** (offline mock mode, `docker compose`, both agents):
  - 240/240 tasks completed (100 sequential + 20 concurrent per agent);
  - 0 transport failures; p50 ~35 ms, p95 ~0.6 s;
  - peak 301 MiB / 512 MiB; no OOM, no restarts.
  - Plus a 30-minute stability watch (`benchmarks/phase15/a2a_soak.json`; see
    `docs/EVALUATION_P15.md`).
- **Live-Gemini inside the containers:** run in the Phase 15-D4 pilot (10 dev
  cases, 9/9 valid v5e cells, 0 transport failures). In-container memory under
  live Gemini was not separately sampled.
- **Gap:** the exact extra allocation on the live path that crossed 320 MiB was not
  isolated. TLS/HTTP client setup measured only ~3 MiB, so the cause is unknown.
  512 MiB gives about 210 MiB of headroom over the measured peak.

## Phase 15-J: cancellation, tracing, and the "5.9 s overhead" (measured)

- **Cancellation.** A client timeout or an upstream `CancelledError` sends
  `tasks/cancel` with a fresh JWT (the original jti is spent). If the task id
  isn't known yet, it is found with `tasks/list` (context id + own message_id).
  The agent cancels the in-flight LLM task. Tested with and without JWT
  (`tests/test_a2a_cancel_trace.py`).
- **Tracing.**
  - The API's X-Request-ID becomes `SpecialistRequest.trace_id` and the
    `X-Request-ID` header on A2A calls.
  - The agent returns `server_s`, `inference_s` and `rate_wait_s`.
  - The diagnosis carries `spans` and `a2a_timing` (discovery, setup, rpc,
    agent server, inference, rate wait, transport, wall).
  - Prometheus: `opspilot_a2a_phase_seconds{phase}`.
- **Overhead, attributed** (offline mock, real containers + JWT, 20 cases,
  `benchmarks/phase15/a2a_latency_breakdown.json`):
  - A2A adds **75 ms p50 / 131 ms p95** per investigation.
  - Per delegation: discovery ~27 ms, transport ~16 ms, setup <0.1 ms.
- **Correction.** The pilot's "~5.9 s A2A overhead" was the legacy
  `a2a_overhead_s`: the **sum** of two **parallel** round trips **including
  remote Gemini inference**, not transport. The legacy field is kept, unchanged,
  for comparability. How the pilot's seconds split between inference and the
  agents' rate limiter (`A2A_AGENT_RPM=5`) was not recorded then. It is now, but
  that split is not claimed until a live re-run.

## Limitations
- RCA + critic are local (2 remote specialists, not 4) — a deliberate scope for the
  8 GB M1; the distributed properties are demonstrated on the specialist fan-out.
- Single snapshot of evidence per delegation; no push notifications/streaming
  partials consumed beyond the final artifact.
- JWT with a shared HMAC secret, not an IdP, mTLS or key rotation. Documented above.
- The `jti` replay store is shared across replicas **on one host** (or a shared
  volume) via `SqliteReplayCache` (`OPSPILOT_A2A__REPLAY_DB`). Replicas on
  different hosts would need a networked store.
- A full live v5e run on the dev split has not been done (the pilot is n=10;
  needs approval).
