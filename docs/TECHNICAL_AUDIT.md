# Technical Audit — Phase 9 Engineering Hardening

**Date:** 2026-11-28
**Scope:** Independent static source-code review of PTS AI — OpsPilot, verified
against the current `main` implementation (commit `ffbc812`).
**Status:** All 17 findings **verified** against the code. None were spurious.
Three findings are **more severe** than originally reported (see notes on #11,
#17).

This document is the input to the Phase 9 plan. It records, per finding: the
verified defect, affected files, severity, the proposed fix, and the acceptance
criteria that must hold before the finding is closed. No code is changed by this
document.

Severity scale: **P0** correctness/safety (can produce a wrong or dangerous
outcome); **P1** architecture/evaluation integrity (undermines the benchmark
thesis or resilience); **P2** improvements (quality, scope, docs).

---

## P0 — Correctness and safety

### P0-1 · RecoveryVerifier reports an unreachable service as "recovered"

- **Verified:** `RecoveryVerifier.verify()` computes `healthy = error_rate <=
  threshold and avg_latency <= threshold` and nothing else. When a service is
  unreachable, `TelemetryTool.fetch_metrics()` returns
  `ServiceMetrics(reachable=False, total_requests=0)`; `error_rate` then divides
  by zero-guard to **0.0** and `avg_latency_s` is **0.0**. Both are within
  thresholds, so a down service is reported **recovered = True**. The verifier
  never reads `reachable` and never requires any post-remediation traffic.
- **Affected:** `src/opspilot_ai/verification/verifier.py`;
  `src/opspilot_ai/schemas/remediation.py` (`VerificationResult`);
  `src/opspilot_ai/tools/telemetry.py` (`ServiceMetrics`).
- **Severity:** **P0.** This is the final safety gate of the closed-loop
  resolver; a false "recovered" closes an incident that is still down.
- **Fix:** Require, as explicit conjuncts, (a) `reachable is True`, (b) a
  successful health check, (c) a minimum count of *fresh* post-remediation
  requests (`total_requests >= min_requests`) so zero-traffic cannot pass, and
  (d) evaluate within a bounded verification window (timeout) with the health
  check. Add `reachable`, `health_ok`, `sample_requests` fields to
  `VerificationResult`. Treat zero-traffic as `recovered = False` with an
  explicit "insufficient evidence" detail.
- **Acceptance criteria:**
  - A verify against an unreachable service returns `recovered = False`.
  - A verify with `total_requests < min_requests` returns `recovered = False`
    with an "insufficient fresh traffic" reason.
  - A verify passes only when reachable + health-ok + fresh traffic + metrics
    within thresholds.
  - Regression test covering each of the three failure modes plus the happy path.

### P0-2 · V4 returns a hypothesis the critic rejected at the iteration limit

- **Verified:** In `v4_langgraph.py`, `_route_after_critic()` returns `"end"`
  when `valid` **or** `iterations >= max_iterations`. On the last iteration a
  rejected hypothesis still ends the graph, and `investigate()` emits that
  hypothesis into the `Diagnosis` with its confidence unchanged and a
  `recommended_remediation` string. There is no record that the diagnosis was
  rejected or inconclusive — downstream `propose_action()` will happily plan an
  executable restart from it.
- **Affected:** `src/opspilot_ai/architectures/v4_langgraph.py`;
  `src/opspilot_ai/schemas/incident.py` (`Diagnosis`);
  `src/opspilot_ai/remediation/planner.py` (consumer).
- **Severity:** **P0.** A critic-rejected RCA can drive a real remediation.
- **Fix:** Add an explicit `DiagnosisStatus` (e.g. `validated` /
  `rejected` / `inconclusive`) to `Diagnosis`. V4 sets `rejected`/`inconclusive`
  when the loop exits with `valid = False` at the cap. The remediation planner
  (see P0-3) must refuse to produce an executable action unless status is
  `validated`. The hypothesis may still be *reported* (for transparency) but
  must not be *actionable*.
- **Acceptance criteria:**
  - A V4 run whose critic rejects at the cap yields `Diagnosis.status !=
    validated`.
  - `propose_action()` returns `None` for a non-validated diagnosis.
  - Regression test using the mock model scripted to reject every attempt.

### P0-3 · Remediation planner lacks confidence/evidence/fault validation

- **Verified:** `propose_action()` returns a restart action whenever
  `top_hypothesis` exists and `fault_type != "unknown"`. There is **no** minimum
  confidence check, **no** evidence check, and the `_FAULT_RISK` lookup
  `.get(fault_type, RiskLevel.MEDIUM)` silently accepts *any* string as a valid
  fault, defaulting unknown faults to MEDIUM risk rather than abstaining.
- **Affected:** `src/opspilot_ai/remediation/planner.py`;
  `src/opspilot_ai/schemas/incident.py`.
- **Severity:** **P0.** Governs whether an action reaches the authorize/approve
  gates at all.
- **Fix:** Make eligibility deterministic and abstaining: require
  `status == validated` (P0-2), `confidence >= min_confidence`, at least one
  supporting `Evidence`, and `fault_type` ∈ an explicit supported-fault set
  (strict membership, not `.get()` default). On any failure return `None` with a
  recorded reason (surfaced in the audit trail as a "plan: abstained" event).
- **Acceptance criteria:**
  - Below-threshold confidence → `None`.
  - Empty evidence → `None`.
  - Unsupported `fault_type` → `None` (no silent MEDIUM default).
  - Eligible diagnosis → a correctly-parameterized action.
  - Regression test per branch; pipeline records the abstention reason.

### P0-4 · Approval is not bound to action / incident / approver / expiry

- **Verified:** `ApprovalDecision` carries only `approved`, `approver` (default
  `"operator"`), `note`. `RemediationAction` has no identity field. The pipeline
  calls `approval.decide(action)` and trusts the boolean; nothing ties the
  decision to a specific action instance, incident, approver identity, or a
  validity window. A decision for one action could authorize another; there is
  no replay/expiry protection.
- **Affected:** `src/opspilot_ai/schemas/remediation.py`;
  `src/opspilot_ai/remediation/pipeline.py`;
  `src/opspilot_ai/guardrails/authorization.py`.
- **Severity:** **P0.** Human-in-the-loop is a core safety claim; an unbound
  approval is not a meaningful control.
- **Fix:** Give `RemediationAction` an immutable `action_id` (content hash of
  type+target+params, or a UUID fixed at construction). Extend `ApprovalDecision`
  with `action_id`, `incident_id`, `approver` (required, non-default identity),
  and `expires_at`. The pipeline must verify the decision's `action_id` ==
  the action's id, `incident_id` matches, and `now < expires_at` before
  executing; any mismatch → reject with an audit event. Keep the decision in the
  audit trail.
- **Acceptance criteria:**
  - Decision whose `action_id` ≠ action → execution refused.
  - Decision whose `incident_id` ≠ incident → refused.
  - Expired decision → refused.
  - Matching, unexpired, identity-bearing decision → executes.
  - Regression tests for each rejection path and the happy path.

---

## P1 — Architecture and evaluation

### P1-5 · No evidence-driven reinvestigation

- **Verified:** On critic rejection, `_route_after_critic()` routes back to
  `root_cause` only. The retry re-runs RCA over the **same** `findings`/`evidence`
  with the critique reason appended — no new telemetry or logs are collected, so
  a second pass has no new information to change its mind.
- **Affected:** `src/opspilot_ai/architectures/v4_langgraph.py`.
- **Severity:** **P1.** Reflection without new evidence is theatre; it inflates
  cost (an extra RCA + critic call) without a path to a better answer.
- **Fix:** Have the critic emit *what evidence is missing* (e.g. logs for a
  service, a specific metric). Route rejection to a targeted collection node that
  fetches that evidence (logs / per-service metrics via the existing
  `TelemetryTool`) and merges it into state before the next RCA. Bound by
  `max_iterations` as today.
- **Acceptance criteria:**
  - A rejection triggers at least one additional *evidence collection* (tool)
    call before the next RCA, visible in `tool_calls`.
  - Test: mock critic requests a named service's logs; assert the collection ran
    and new evidence entered state.

### P1-6 · InMemorySaver instead of persistent checkpointing

- **Verified:** `registry.py` builds V4 with `InMemorySaver()`. State is lost on
  process exit, so the "durable/resumable" property is not real (see P2-17).
- **Affected:** `src/opspilot_ai/architectures/registry.py`;
  `src/opspilot_ai/architectures/v4_langgraph.py`.
- **Severity:** **P1.**
- **Fix:** Use LangGraph's SQLite checkpointer (`langgraph-checkpoint-sqlite`,
  file under `data/local/`) where a durable, resumable graph is actually
  claimed/needed. Keep InMemory for tests. Implement and test explicit resume:
  invoke, interrupt/drop, re-invoke on the same `thread_id`, assert it resumes
  rather than restarts. No new heavy infra (SQLite only — consistent with
  ADR-0006 and the 8 GB constraint).
- **Acceptance criteria:**
  - A graph checkpointed to SQLite, after a simulated restart, resumes from the
    last checkpoint for the same `thread_id`.
  - Resume semantics covered by a test; InMemory still used in unit tests.

### P1-7 · V4 cost accounting uses one model name for all calls

- **Verified:** V4 uses `fast_model` for specialists and `strong_model` for
  RCA/critic, and sums tokens across both. But `investigate()` computes
  `estimate_cost(getattr(self._model, "model", ""), in_tokens, out_tokens)` —
  a single (default) model name applied to the summed tokens. Per-invocation
  model identity, and therefore per-model pricing, is lost.
- **Affected:** `src/opspilot_ai/architectures/v4_langgraph.py`;
  `src/opspilot_ai/architectures/langchain_model.py`;
  `src/opspilot_ai/schemas/incident.py`.
- **Severity:** **P1.** Corrupts the cost axis of the benchmark — the project's
  central thesis is cost/accuracy trade-off.
- **Fix:** Record per-invocation `(model, input_tokens, output_tokens)` tuples
  in graph state (new reducer-accumulated list), and compute cost as the sum of
  `estimate_cost` per entry. Carry a per-model cost breakdown on `Diagnosis`
  (optional) for transparency.
- **Acceptance criteria:**
  - A V4 run with distinct fast/strong model names computes cost from each
    model's own tokens and price.
  - Test asserts cost = Σ per-model estimate, not a single-model estimate.

### P1-8 · LLM invocation / retry / rate-limit / timeout not centralized

- **Verified:** Three inconsistent paths. `LiteLLMClient` (core) retries only
  `RETRYABLE_EXCEPTIONS` and applies the `RateLimiter`. `langchain_model.
  ainvoke_with_retry` (used by V2, V4) retries `retry_if_exception_type(
  Exception)` — i.e. **all** exceptions, including auth/validation — and applies
  **no** rate limiting. V3 (`_structured_call`) calls `bound.ainvoke` directly
  with **no retry and no rate limiting**. So transient-only retry is violated and
  free-tier RPM protection is absent for every LangChain architecture.
- **Affected:** `src/opspilot_ai/architectures/langchain_model.py`;
  `v2_single_agent.py`; `v3_sequential.py`; `v4_langgraph.py`;
  `src/opspilot_ai/llm/rate_limiter.py`.
- **Severity:** **P1.**
- **Fix:** One shared invocation helper (transient-only retry classification,
  shared `RateLimiter`, timeout) used by V2/V3/V4. Replace the broad
  `Exception` retry with a transient-only predicate (map LiteLLM transient
  exceptions). Give V3 the same helper (it currently has none).
- **Acceptance criteria:**
  - A non-transient error (e.g. auth) is raised immediately, not retried, by the
    shared helper.
  - A transient error is retried with backoff.
  - V2, V3, V4 all route through the shared helper and share rate limiting.
  - Tests for retry-classification and that all three call the helper.

### P1-9 · Benchmark answer leakage via IDs and descriptions

- **Verified:** The runner builds `Incident(incident_id=scenario.id,
  description=scenario.title)`. Scenario IDs (`order-crash`,
  `payment-latency-cascade`) and titles ("Order-service crashes under load",
  "Payment latency causes a checkout cascade") name the root-cause **service and
  fault type** directly. V2's prompt injects `incident.description`, so the model
  is handed the answer.
- **Affected:** `src/opspilot_ai/evaluation/__main__.py`;
  `src/opspilot_ai/evaluation/scenarios.py`;
  `simulation/scenarios/*.yaml` (`id`, `title`, `description`).
- **Severity:** **P1.** Directly invalidates accuracy numbers for LLM
  architectures.
- **Fix:** Feed architectures an **anonymized** incident id (e.g. `INC-001`,
  hashed) and a **symptom-only** description (customer-visible symptoms, no
  service/fault names). Keep the leaky `title`/`explanation` only in the
  ground-truth/scoring path, never in the `Incident` handed to an architecture.
  Add a symptom field to scenarios or derive symptoms from `expected_symptoms`.
- **Acceptance criteria:**
  - The `Incident` passed to `investigate()` contains no root-cause service or
    fault-type token.
  - A test asserts anonymized id + symptom-only description for every scenario.
  - Re-measure (see P2-15) and update EVALUATION.md honestly.

### P1-10 · Evaluation conflates failure classes

- **Verified:** The runner catches `except Exception` and records a blank
  `Diagnosis` scored as a miss, and `wait_healthy()` failure does `continue` —
  silently dropping the scenario entirely. Reports expose only accuracy. There is
  no separation of: infrastructure failure (sim not healthy), provider failure
  (429/timeout), abstention (unknown/no hypothesis), and genuine incorrect
  diagnosis.
- **Affected:** `src/opspilot_ai/evaluation/__main__.py`;
  `src/opspilot_ai/evaluation/runner.py`; `report.py`.
- **Severity:** **P1.** A provider 429 currently looks identical to a wrong
  answer; dropped scenarios vanish from the denominator.
- **Fix:** Add an outcome `status` enum (`correct` / `incorrect` / `abstained` /
  `provider_error` / `infra_error`). Classify at catch sites. Report counts per
  class; compute accuracy over *attempted, non-infra* runs and report coverage
  separately. Never silently drop a scenario.
- **Acceptance criteria:**
  - Each outcome carries a status; report shows per-class counts.
  - A simulated provider error is classified `provider_error`, not `incorrect`.
  - An unreachable sim is `infra_error` and counted, not dropped.
  - Tests for each classification.

### P1-11 · Non-unique thread_id causes live checkpoint contamination

- **Verified (worse than reported — this is active, not latent):** V4's
  `thread_id = incident.incident_id`, and the benchmark `incident_id =
  scenario.id`, which is **stable across repeats**. `run()` builds the V4
  architecture **once** and loops `repeats × scenarios` against the same
  `InMemorySaver`. On repeat 2+ of the same scenario, LangGraph finds a completed
  checkpoint for that `thread_id` and **resumes the finished state** instead of
  re-investigating — so `--repeats` on V4 does not produce independent trials.
- **Affected:** `src/opspilot_ai/evaluation/__main__.py`;
  `src/opspilot_ai/architectures/v4_langgraph.py`;
  `src/opspilot_ai/architectures/registry.py`.
- **Severity:** **P1.** Silently corrupts variance measurement for V4.
- **Fix:** Use a unique execution id per run as the checkpoint key (e.g.
  `f"{run_id}:{scenario.id}:{rep}"`), where `run_id` is a per-benchmark UUID.
  Keep `incident_id` as the logical id but derive `thread_id` from the execution
  id. Alternatively build a fresh checkpointer per cell. Pick one, document it.
- **Acceptance criteria:**
  - Two repeats of the same scenario on V4 execute the graph twice (assert LLM
    calls > 0 on both), not resume.
  - Test constructs two runs with distinct execution ids and asserts no state
    bleed.

### P1-12 · No multi-root-cause evaluation support

- **Verified:** `Scenario.expected_root_cause` is a single `RootCause` and
  `score_diagnosis` compares only `top_hypothesis` to it. The existing
  `multi-fault-order-masks-payment` scenario is modeled as a single expected
  cause (the blocker), so simultaneous/ranked causes cannot be expressed or
  scored.
- **Affected:** `src/opspilot_ai/evaluation/scenarios.py`;
  `src/opspilot_ai/evaluation/runner.py`.
- **Severity:** **P1.**
- **Fix:** Allow `expected_root_causes: list[RootCause]` (keep the singular as a
  back-compat alias). Score with a primary-cause match plus a secondary/recall
  metric over the ranked hypotheses. Keep the "fix the blocker first" semantics
  explicit.
- **Acceptance criteria:**
  - A scenario can declare ≥2 expected causes.
  - Scoring reports primary correctness and multi-cause recall.
  - Tests for single- and multi-cause scoring.

### P1-13 · Simulation ports exposed on all interfaces; no CPU limit

- **Verified:** `docker-compose.yml` maps `ports: ["8080:8080"]` etc., which
  binds `0.0.0.0` (all host interfaces). Services set `mem_limit: 256m` but **no**
  CPU limit.
- **Affected:** `simulation/docker-compose.yml`.
- **Severity:** **P1** (local exposure; resource safety on an 8 GB host).
- **Fix:** Bind to localhost: `127.0.0.1:8080:8080` (and 8081/8082). Add a CPU
  cap per service (`cpus: "0.5"` or deploy limits suited to Colima's 2 CPU
  budget).
- **Acceptance criteria:**
  - Ports bind only to `127.0.0.1`.
  - Each service has an explicit CPU limit; stack still runs under Colima
    2 CPU / 3 GB.
  - ADR-0003 updated to note the localhost/CPU constraints.

---

## P2 — Improvements

### P2-14 · Evaluate a multi-tier adaptive router

- **Verified:** `AdaptiveRouter` is two-tier only (cheap `V1` → one escalation of
  `V2` or `V4`). There is no selection among V1/V2/V3/V4 by evidence
  sufficiency, complexity, risk, or cost.
- **Affected:** `src/opspilot_ai/routing/router.py`; evaluation.
- **Severity:** **P2.**
- **Fix:** Prototype a multi-tier router *behind the benchmark*, selecting tier
  by deterministic signals (evidence sufficiency, incident complexity, risk,
  cost budget). **Only keep it if it beats the current router on measured
  cost/accuracy** — do not add complexity without justification (per CLAUDE.md).
- **Acceptance criteria:**
  - Measured comparison vs the 2-tier router in EVALUATION.md.
  - Kept only if it wins on a stated metric; otherwise documented as rejected
    with the numbers.

### P2-15 · Expand evaluation: diverse held-out scenarios + repeated trials

- **Verified:** 6 scenario YAMLs today; EVALUATION tables are largely single-run,
  3-scenario. Memory notes free-tier RPM throttling on bursts.
- **Severity:** **P2.**
- **Fix:** Add diverse, held-out incident scenarios (new fault shapes, services,
  multi-fault), run with `--repeats`, report variance. Respect P1-9 (no leakage)
  and the no-fabrication rule. **Any live LLM runs require explicit approval**
  (billable-adjacent, and RPM-limited); default to mock for CI.
- **Acceptance criteria:**
  - ≥3 new held-out scenarios; repeated-trial numbers with variance in
    EVALUATION.md, clearly dated and marked mock vs live.

### P2-16 · Frontend data hand-copied, not generated

- **Verified:** `frontend/src/data.ts` is hand-authored ("Real measured data …
  (docs/EVALUATION.md)") and can drift from `benchmarks/report.json`.
- **Affected:** `frontend/src/data.ts`; `benchmarks/report.json`;
  `src/opspilot_ai/evaluation/report.py`.
- **Severity:** **P2.**
- **Fix:** Generate the frontend benchmark data from the machine-readable
  `report.json` (a small build/codegen step emitting `data.ts` or a JSON the app
  imports). Keep narrative copy separate from measured numbers.
- **Acceptance criteria:**
  - Frontend numbers derive from `report.json` via a repeatable step.
  - A check/test fails if committed frontend data diverges from the report.

### P2-17 · Documentation overclaims

- **Verified:**
  - PROGRESS.md:182 and ADR-0004 describe LangGraph state as "durable,
    resumable" — false with `InMemorySaver` (see P1-6).
  - ADR-0005:56 and frontend copy call the restart "idempotent" without
    qualification — restart-as-first-response is reasonable but the idempotency
    claim needs scoping.
  - EVALUATION.md:75–76 reports theoretical `cost_usd` while free-tier actual is
    $0 — needs consistent "estimated/theoretical" labeling.
  - **EVALUATION.md:149 is internally contradictory:** it states "V4 is the most
    expensive" while the same table (and `data.ts`) shows **V2 $0.0051 > V4
    $0.0047**. V4 is *slowest*, not *most expensive*.
- **Affected:** `docs/PROGRESS.md`, `docs/EVALUATION.md`,
  `docs/adr/0004-*.md`, `docs/adr/0005-*.md`, `frontend/src/data.ts`,
  `README.md`.
- **Severity:** **P2** (integrity of claims; the project's value is its honesty).
- **Fix:** Correct each claim: durable/resumable only where SQLite checkpointing
  is actually used; scope the idempotency claim; label costs "estimated
  (theoretical list price); free-tier actual $0" consistently; fix the
  "most expensive" statement to match the measured numbers (slowest, not
  costliest — or re-measure).
- **Acceptance criteria:**
  - No remaining claim of durability/resumability for an in-memory path.
  - Cost language consistent and labeled estimated.
  - The V4 cost/latency statement matches the report numbers.

---

## Constraints honored by this plan

- Preserves the four-architecture comparison + router.
- 8 GB M1 / Colima compatible; **no** Kubernetes, PostgreSQL, or heavy infra —
  SQLite only (P1-6) consistent with ADR-0006.
- No fabricated results; live re-measurement (P1-9, P2-15) is **gated on
  explicit approval** because it is RPM-limited and billable-adjacent.
- A regression test accompanies every confirmed bug (P0-1…P1-13).
- mypy strict, Ruff, pytest must stay green.
- ADRs, ARCHITECTURE.md, PROGRESS.md, EVALUATION.md updated as part of the work.

## Suggested closing order

P0-3 and P0-2 and P0-1 and P0-4 (safety core) → P1-8 (shared LLM path, unblocks
V2/V3/V4 edits) → P1-7, P1-5, P1-6, P1-11 (V4/eval mechanics) → P1-9, P1-10,
P1-12 (eval integrity) → P1-13 (sim) → P2-17 (docs truth) → P2-16 → P2-14, P2-15
(gated on approval for any live runs).

## Resolution status (2026-11-28)

**Shipped in Phase 9** (branch `phase-9-hardening`, 4 waves, each with regression
tests; `make check` green at every boundary — 162 passed, mypy strict + Ruff
clean): **P0-1, P0-2, P0-3, P0-4, P1-5, P1-6, P1-7, P1-8, P1-9, P1-10, P1-11,
P1-12, P1-13, P2-16, P2-17.** See ADR-0009.

**Deferred to Phase 10** (per operator decision — keeps Phase 9 reviewable):
- **P2-14** multi-tier adaptive router — prototype + measure; keep only if it wins.
- **P2-15** diverse, held-out scenarios + repeated trials — the real test of the
  multi-agent advantage.
- **Live re-measurement of LLM accuracy** on the now-leak-free harness (P1-9). The
  pre-Phase-9 numbers are retained and clearly marked "pending re-measure" in
  EVALUATION.md; a live Gemini re-run is **gated on explicit operator approval**
  (free-tier RPM-limited, billable-adjacent) and must not be fabricated.
