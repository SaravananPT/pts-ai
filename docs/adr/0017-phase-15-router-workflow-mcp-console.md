# ADR-0017: Phase 15 D–J: evidence router, durable remediation workflow, MCP client, API protection, operator console

**Status:** Accepted
**Date:** 2026-12-14
**Context:** `docs/PHASE15_STATUS.md`, `docs/EVALUATION_P15.md` (Components 5–18)

## 1. Route on evidence, not probe confidence (`routing/evidence_router.py`)

- **Problem.** The confidence-only router escalated 21 unnecessary dev cases and
  missed 7.
- **Decision.** A pure `decide_route(assessment, probe)`.
  - Healthy shortcut only if there are no contradictions.
  - Heavy on contradictions, insufficient telemetry or more than one root
    candidate.
  - The probe is accepted only if confident, corroborated, gate-passed **and**
    the single root candidate.
  - Otherwise mid, then heavy.
- **Alternatives.**
  - A learned router: no labelled routing data beyond the evaluation set, so it
    would be tuned on the test.
  - Always heavy: 3.4× the calls.
- **Measured.**
  - Routing accuracy, held-out: 51.9% → 74.1%.
  - Live dev: 88.9% at 1.09 calls/case vs v4e at 79.6% and 3.69. The CIs
    overlap, so no accuracy superiority is claimed.
- **Failure behaviour.** Unseen mechanisms that V1+ labels confidently are
  missed escalations. CI caps them (dev ≤2, held-out ≤1).

## 2. Remediation as a durable state machine in SQLite (`remediation/workflow.py`)

- **Problem.** Approval and execution happened in one request, with no
  durability, no separation of duties and no crash semantics.
- **Decision.**
  - proposed → approved (a different identity, with a TTL) → executing (CAS) →
    executed / failed / outcome_unknown;
  - a durable `dispatched_at` intent marker committed before the side effect;
  - lease-based `recover_interrupted`;
  - lost-response replay; idempotency keys.
- **Alternatives.**
  - Temporal / Step Functions: correct for multi-service, but they're
    infrastructure with no benefit for one local process.
  - An in-memory workflow: loses state on restart.
- **Guarantee.** At-most-once dispatch and idempotent duplicates. Exactly-once
  is **not** claimed: it would need an executor that dedupes by action id.

## 3. Consume MCP tools for real (`tools/mcp_telemetry.py`)

- **Problem.** The MCP server had no consumer.
- **Decision.** An MCP client implementing the same `TelemetrySource` interface,
  with a read-only allow-list and schema checks at discovery (fail closed).
- **Measured.** 216/216 identical diagnoses vs direct; about 1.4 ms per diagnosis
  (in-memory).
- **Alternative.** Keep direct calls only: simpler, but then "MCP integration"
  could not be claimed.

## 4. Protect the API in-process (`api/limits.py`, middleware)

- **Decision.** Per-identity token bucket → 429 + Retry-After. A concurrency cap
  on diagnosis endpoints. Size limits (413/411).
- **Alternatives.**
  - A gateway limiter: the production choice for per-IP limits, but it doesn't
    know roles.
  - Redis: ruled out (it adds infrastructure solely for this).
- **Trade-off.** Process-local: N replicas means N× the limit. Documented.

## 5. Operator console on the real API (`frontend/src/Console.tsx`)

- **Problem.** The dashboard was a static historical report.
- **Decision.** A typed fetch client and one console page. Keys are kept in
  sessionStorage. Replay mode uses dev fixtures only, with no ground truth
  sent. The historical report is kept at `#report` with a banner.
- **Alternatives.**
  - React Query or Redux: unnecessary for about 15 endpoints.
  - WebSockets: diagnoses are request/response.
- **Measured.** A browser run against the real API found and fixed 6
  integration bugs. Live execution is not demonstrated in the browser.

## 6. Live evaluation under a hard budget (`evaluation/live_batch.py`)

- **Decision.** Retries are forced off. Every provider attempt goes into a
  persistent ledger, and the worst case is reserved per case. The run resumes
  without re-billing and stops after 2 consecutive provider errors. Reports give
  accuracy among completed, end-to-end, first-attempt end-to-end and
  operational-failure rate.
- **Why.** Dropping 503s from the denominator would have overstated v4e
  (82.0% among completed before retries vs 75.9% first-attempt end-to-end).
