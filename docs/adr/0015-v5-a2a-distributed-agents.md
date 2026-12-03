# ADR-0015 — V5: distributed agents over the A2A protocol

**Status:** Accepted (2026-12-03)
**Context:** V1–V4 answer *when agentic reasoning earns its cost*. None of them
show **production agent interoperability** — specialists as independent,
separately-deployed, separately-owned services that communicate over a standard.
V5 adds that axis using the official Agent-to-Agent (A2A) protocol, so the project
can discuss (and measure) distributed orchestration, not just in-process graphs.
Shipped with 248 passing tests (12 new), mypy-strict, Ruff, and a cross-container
smoke target. Existing architectures, tests and benchmark results are unchanged.

## Decision
Implement **V5A2ADistributed** (`architectures/v5_a2a.py`, id `v5`): V4's exact
graph and prompts, but the telemetry and dependency specialists are **independent
A2A servers** (`a2a/agent_server.py`, one image / role via env, Docker) that the
orchestrator discovers (Agent Card) and delegates to **concurrently** over A2A
JSONRPC (`a2a/client.py`). RCA + critic remain local orchestrator nodes reusing
V4's prompts/schemas — so V5 is V4 **plus the A2A transport**, a clean A/B.

- **SDK:** `a2a-sdk[http-server]==1.4.x` (Protocol 1.0). HTTP/JSONRPC only — **no
  gRPC** (avoids grpcio on M1), no push notifications.
- **Scope:** 2 remote specialists (not 4). RCA/critic are sequential aggregation —
  remoting them adds cost + failure surface without demonstrating anything new. 2
  containers (~600 MB) keep it 8 GB-M1-safe. The distributed properties are shown
  on the concurrent specialist fan-out.
- **Reuse, no refactor:** prompts/schemas imported from `v4_langgraph`; evidence
  collection, checkpointing, remediation planner/pipeline, eval runner/report/
  live-store all reused. V4 is untouched.
- **Safety:** a communication failure (unreachable/timeout/failed task) is typed
  (`A2AError`), recorded (`a2a_failures`), surfaced as a degraded finding, and
  **forces the diagnosis out of VALIDATED** — never a silent success. The
  deterministic remediation gate still applies.
- **Correlation:** `incident_id` == LangGraph `thread_id`; A2A `context_id` =
  `a2a-{incident_id}` — one incident traceable across orchestrator + both agents.
- **Metrics:** `Diagnosis` gains additive A2A fields (calls, failures, retries,
  timeouts, overhead, tasks completed; 0 for V1–V4); `report.py` adds an A2A table
  (overhead, remote-failure rate, task completion).

## When are distributed agents preferable to shared-state orchestration?
Prefer A2A/distributed when you need **operational** properties: independent
deployment/scaling/ownership of specialists; fault isolation (one agent crashing
must not take down the investigation); polyglot or third-party agents; a standard
contract across org boundaries. Prefer V4-style **shared-state in-process** when
specialists are co-owned and co-deployed and you want the **lowest latency/cost**
and simplest operations — the network round-trip and (de)serialization are pure
overhead when everything already runs in one trusted process. A2A does **not** make
diagnoses more accurate (same reasoning); claiming otherwise would be dishonest.

## Alternatives considered
- *gRPC binding* — rejected: heavier (grpcio build on M1), JSONRPC/HTTP suffices.
- *All 4 agents remote* — rejected for 8 GB M1 / overengineering (see Scope).
- *Simulate A2A with plain REST / in-process calls* — rejected: the requirement is
  genuine protocol interoperability (Agent Cards, task lifecycle, artifacts), not a
  look-alike. We use real SDK features end-to-end (verified by integration tests).
- *New LLM provider for the agents* — rejected: reuse the existing Gemini/LiteLLM
  abstraction.

## Failure behavior & verification
`make check` green. Unit tests mock the LLM; integration tests run a **real**
uvicorn A2A server on 127.0.0.1 and cover card discovery, successful + concurrent
tasks, structured artifacts, bearer auth, invalid requests, timeouts, remote-down,
and the full V5 orchestrator — including the explicit test that a remote failure is
never a VALIDATED success. `make a2a-up` builds and starts both containers, which
serve Agent Cards and accept A2A tasks (cross-container protocol confirmed); a
known uvicorn-PID-1/base-image lifecycle quirk currently cuts the in-container
live-Gemini completion (see "Verification status" in docs/V5_A2A.md) — a follow-up,
not an A2A-protocol defect. The live V5-vs-V4 benchmark is gated on approval +
Gemini quota (resumable).
