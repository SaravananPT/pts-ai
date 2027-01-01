# 12. Distributed tracing, correlation and A2A cancellation. Status: implemented (in-process spans + Prometheus; no OTel collector)

**Problem.**
- The pilot reported "5.9 s A2A overhead" with no breakdown.
- A cancelled investigation left remote agents burning LLM quota.
- There was no way to follow one request across the API, the orchestrator and
  the agents.

## Source

- **Correlation.** `api/app.py`: the X-Request-ID middleware accepts the
  header if it is ≤64 printable characters, otherwise generates a uuid4. It
  binds the ID to structlog contextvars and echoes it.
  `v5_a2a._trace_id()`: the request id, else `inc-<incident_id>`.
- **Propagation.** `SpecialistRequest.trace_id` and the `X-Request-ID` header
  on A2A calls, logged by the agent.
- **Spans.** `a2a/client.py::CallStats` (discovery, setup, rpc, last_rpc,
  retries, timeouts, cancel_sent).
  `SpecialistResult.server_s / inference_s / rate_wait_s` are measured agent-side.
  `investigation_core.a2a_timing_summary(spans)` aggregates them.
- **Metrics.** `api/metrics.py`: `opspilot_a2a_phase_seconds{phase}`, plus HTTP,
  LLM, token, cost and remediation series.
- **Cancellation.** `A2ASpecialistClient._send_once` catches `CancelledError`,
  then `_cancel_remote(...)`; on the agent side,
  `SpecialistAgentExecutor.cancel` logs `a2a.task_cancelled`.

## Real span output (`examples.json`; fake model with 0.3 s per agent, real servers)

```
dependency: a2a.round_trip 0.368  = discovery 0.025 + setup 0.000 + rpc 0.330 + residual 0.013
            a2a.rpc 0.330         = agent.execute 0.301 (agent.llm 0.301, rate_wait 0.0) + transport 0.028
telemetry:  a2a.round_trip 0.354  (same shape)
summary:    round_trip_s 0.722 (SUM of both)  wall_s 0.368 (they ran in parallel)
            transport_s 0.041  discovery_s 0.052  retry_s 0.027 (residual; retries=0)
```

**`retry_s` is a residual**: round trip − (discovery + setup + rpc). With
retries > 0 it holds failed attempts and backoff. With 0 retries it is client
bookkeeping (JWT minting, parsing), about 13 ms per call here.

## The ~6 s v5e overhead, attributed (measured, not assumed)

Offline: real containers, JWT, mock model in both paths, 20 dev cases, 40
delegations (`a2a_latency_breakdown.json`).

| Phase per delegation | p50 | p95 |
|---|---|---|
| Discovery (card GET + check) | 26.6 ms | 63.3 ms |
| Client setup | 0.06 ms | 0.1 ms |
| Transport (network, JSON-RPC/SSE, agent HTTP stack, JWT + replay write) | 16.0 ms | 46.8 ms |
| Agent inference (mock) | 8.4 ms | 66.8 ms |
| Agent rate-limit wait | 0.0 | 0.03 ms |
| **Per investigation: A2A extra over in-process** | **75 ms** | **131 ms** |

**Conclusion.** Transport and setup add about 0.1 s. The pilot's 5.9 s was
the legacy `a2a_overhead_s`, which **sums** two parallel round trips
**including remote Gemini inference**. Of the remaining gap, rate-limit wait
(the agents ran at `A2A_AGENT_RPM=5` in the pilot) **was not measured then**;
it is measured now (`agent_rate_wait_s`). A live re-run is needed to split the
pilot's seconds between inference and rate wait. **Not claimed.**

## Cancellation (`tests/test_a2a_cancel_trace.py`, 4 tests)

1. The orchestrator task is cancelled mid-delegation.
2. The client knows the task id from streamed events, or else finds it with
   `tasks/list` by context id, matching its own `message_id` (3 tries; this
   handles the race where the cancel arrives before the first event).
3. It sends `tasks/cancel` with a **fresh JWT** (the original jti is spent; replay
   protection would reject a reused token) and a 2 s timeout.
4. The agent's executor cancels the LLM task and logs `a2a.task_cancelled`.

Tested (4 tests; the timeout one runs both with and without JWT):

- **Timeout:** the remote model call is cancelled (the agent's in-flight LLM
  task sees cancellation and never finishes), `cancel_sent=True`, and the call
  returns within timeout + ≤2 s.
- **Upstream cancellation** of the orchestrator propagates to the agent.
- **A completed task is unaffected:** the trace id crosses the wire
  (`trace-abc`), and rate-wait (0.18–0.35 s) is separated from inference.
  Phase invariants hold: server ≥ inference + rate wait, rpc ≥ server.
- **v5 diagnoses** carry spans and wall time.
**Overhead** is one extra RPC only on cancellation, plus a
`tasks/list` when the id isn't known yet.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Request-ID acceptance | ≤64 printable chars | Operational configuration |
| Cancel timeout / lookup tries | 2 s / 3 | Inference/API configuration |
| `request_timeout_seconds` | 45 s | Inference/API configuration |
| Metric buckets | Prometheus defaults | Operational configuration |

## Design decisions and alternatives

- **In-process spans + Prometheus**, not OpenTelemetry + Jaeger/Tempo: an OTel
  collector adds two more containers on an 8 GB laptop. The span fields map
  1:1 to OTel attributes. **Proposed**: an OTel exporter behind a setting.
- **LLM tracing** (Langfuse/LangSmith) is **deferred**. Tokens, cost and
  latency per call are already in the diagnosis and in Prometheus; prompts
  aren't exported, deliberately (no secrets or telemetry leave the machine).

## Interview Q&A

- **Why measure agent-side time?** Without it, client-observed latency
  can't separate transport from inference: `transport = rpc − server`.
- **Why a fresh token for cancel?** Every token is single-use (jti). Reusing
  the send token would be rejected as a replay.
