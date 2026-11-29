# OpsPilot AI — Architecture

This document tracks the **current** system architecture. It grows with each
phase. As of Phase 1 only the foundation exists.

## Design principles

1. **Provider independence.** The system depends on an `LLMClient` abstraction
   and Pydantic data contracts, never on a vendor SDK. LiteLLM is the only
   component that speaks a provider's wire protocol.
2. **Config at the edge.** All configuration is typed and loaded once from the
   environment in `config/settings.py`. No other module reads `os.environ`.
3. **Determinism outside the model.** Routing, authorization, and validation
   are deterministic code. The LLM reasons; it does not hold privileges.
4. **Measure, don't assume.** Architectures exist to be benchmarked, not
   asserted superior.

## Current layers (Phase 1)

```
            ┌─────────────────────────────────────────────┐
            │                config (settings)             │
            │   env → typed Settings (LLM provider/model)  │
            └───────────────┬─────────────────────────────┘
                            │ injected
                            ▼
   schemas (Pydantic) ──► llm (provider-independent client layer)
   Message / LLMResponse    ├─ provider.py   registry: provider → LiteLLM slug
   TokenUsage / ToolCall    ├─ base.py       LLMClient ABC + UsageTotals
                            ├─ client.py     LiteLLMClient (retry/rate/cost)
                            ├─ mock.py       MockLLMClient (offline, for tests)
                            └─ factory.py    build_llm_client(settings)
                            │
                            ▼
                     logging (structlog)
```

### `config/`
`Settings` (root) + nested `LLMSettings`. Env prefix `OPSPILOT_`, nested
delimiter `__`. API keys are `SecretStr`. `get_settings()` is a cached
singleton.

### `schemas/`
Provider-neutral contracts: `Role`, `Message`, `ToolCall`, `TokenUsage`,
`LLMResponse`. `Message.to_wire()` / `ToolCall.to_wire()` render the OpenAI/
LiteLLM dict format at the boundary.

### `llm/`
- **`provider.py`** — the *only* place provider strings live. Maps each provider
  to its LiteLLM slug and standard API-key env var. `resolve_model()` builds the
  fully-qualified model id (and passes through already-qualified ids).
- **`base.py`** — `LLMClient` ABC (async `complete`) and `UsageTotals` for
  cumulative token/cost accounting (feeds benchmarking later).
- **`client.py`** — `LiteLLMClient`: builds params, applies a client-side rate
  limiter, retries transient errors with exponential backoff (via `tenacity`),
  normalizes the response, tracks tokens and theoretical cost.
- **`mock.py`** — `MockLLMClient`: scripted/queued/callable responses, fully
  offline. Lets the whole stack run in CI without keys or cost.
- **`factory.py`** — `build_llm_client()`: returns the mock client when provider
  is `mock`, otherwise the LiteLLM client. The single seam agents use.

### `logging.py`
structlog configuration. Console renderer locally, JSON renderer in production
(`OPSPILOT_LOG_JSON=true`). Secrets never enter log output.

## Reliability & cost controls (Phase 1)

| Concern | Mechanism | Config |
|---|---|---|
| Timeouts | per-call `timeout` passed to LiteLLM | `timeout_seconds` |
| Transient failures | `tenacity` retry on `Timeout`/`RateLimitError`/connection/5xx | `max_retries`, `retry_base_delay`, `retry_max_delay` |
| Free-tier quotas | in-process spacing limiter | `requests_per_minute` |
| Cost/token tracking | `LLMResponse.usage` + `UsageTotals`; `litellm.completion_cost` | — |
| Offline testing | `mock` provider | `OPSPILOT_LLM__PROVIDER=mock` |

## Simulation layer (Phase 2)

A deliberately breakable microservice environment lives under `simulation/`
(package `opspilot_sim`, a uv workspace member). It produces the real telemetry
the agents investigate.

```
   client → api-gateway → order-service → payment-service
              :8080          :8081            :8082
   one image (opspilot-sim), three roles chosen by SIM_* env vars
```

- **config.py** — env-driven `ServiceConfig` (name, port, business path,
  downstream dependencies as JSON).
- **telemetry.py** — JSON logs to stdout, Prometheus metrics (`/metrics`),
  trace-id propagated via the `x-trace-id` header across the chain.
- **faults.py** — `FaultStore` applies injected faults (latency/error/cpu/
  memory/crash) per request.
- **clients.py** — downstream calls with timeouts; a failure here is how one
  service's fault cascades upstream.
- **app.py / __main__.py** — FastAPI factory + uvicorn entrypoint.

Runtime control: `POST /_control/fault` injects an incident; the driver
(`simulation/scenarios/run_scenario.py`) injects, drives traffic, reports
outcomes vs. the labeled ground truth, and always clears faults afterwards.
Runs on **Colima** (2 CPU / 3 GB), each container capped at 256 MB. See ADR-0003.

## Resolution layer (Phase 5)

Closed-loop, safe autonomous remediation:

```
detect (architecture) ─▶ propose (deterministic planner) ─▶ AUTHORIZE (allow-list,
  no LLM) ─▶ APPROVE (human-in-the-loop) ─▶ execute (least-privilege docker restart)
  ─▶ settle ─▶ verify recovery (fresh telemetry) ─▶ audit
```

- **`schemas/remediation.py`** — RemediationAction (immutable content-hash
  `action_id`), AuthorizationResult, ApprovalDecision (bound to action_id +
  incident_id + approver + expiry), RemediationPlan, VerificationResult,
  AuditEvent, ResolutionReport.
- **`guardrails/authorization.py`** — `ActionAuthorizer`: deterministic
  `(action_type, target)` allow-list. The LLM proposes; it never authorizes.
- **`remediation/planner.py`** — deterministic, *abstaining* eligibility
  (validated diagnosis + min confidence + evidence + supported fault) → restart.
- **`remediation/executor.py`** — `DockerRestartExecutor`: can only restart an
  allow-listed container; validated argv; a restart is a safe, reversible first
  response (not a strictly idempotent one).
- **`remediation/pipeline.py`** — orchestrates the stages; any stage can veto;
  every step audited. Verifies the approval is bound to this action/incident and
  unexpired before executing. `ApprovalPolicy` (AutoApprove / interactive prompt).
- **`verification/verifier.py`** — confirms recovery from *positive* fresh
  evidence: reachable + health-checked + minimum fresh traffic within thresholds,
  inside a bounded window. Zero telemetry is never read as healthy.

Run: `make resolve SCENARIO=payment-latency-cascade`. See ADR-0005.

## Memory layer (Phase 5b)

`memory/store.py` — `IncidentMemory`, a SQLite-backed long-term store of past
incidents and their resolutions (`record` / `recent` / `find_similar`). The
resolution pipeline records every report and, during diagnosis, surfaces a
`recall` audit step when a similar `(service, fault)` incident was seen before.
SQLite keeps the footprint tiny; the interface is the seam to upgrade to
Postgres/pgvector for semantic recall (ADR-0006). DB lives in `data/local/`
(gitignored).

## Planned layers (future phases)

`agents/`, `orchestration/`, `routing/`, `tools/`, `memory/`, `knowledge/`,
`guardrails/`, `evaluation/`, `api/` — added as each phase implements them, per
`PROJECT_PLAN.md`. Each introduction is justified in an ADR.
