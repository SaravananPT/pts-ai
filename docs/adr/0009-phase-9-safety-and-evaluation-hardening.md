# ADR-0009 — Phase 9 safety & evaluation hardening

**Status:** Accepted (2026-11-28)
**Context:** an independent static source-code review (recorded, verified, in
`docs/TECHNICAL_AUDIT.md`) found correctness/safety defects in the closed-loop
resolver and integrity defects in the benchmark. This ADR records the decisions
taken to fix them without changing the project's thesis or footprint.

## Decisions

### Safety (the resolver must fail closed)

1. **Recovery requires positive evidence.** `RecoveryVerifier` now confirms
   recovery only from `reachable` + a health check + a minimum of fresh
   post-remediation traffic within error/latency thresholds, evaluated inside a
   bounded polling window. *Why:* missing telemetry defaults to zero, and the
   previous "error_rate ≤ t and latency ≤ t" test read a **down** service
   (0 requests → 0 error rate) as recovered — the worst possible false positive.

2. **A diagnosis carries a trust status.** New `DiagnosisStatus`
   (`validated`/`rejected`/`inconclusive`). V4 marks a critic-rejected hypothesis
   `rejected` even though it still reports it. *Why:* a hypothesis the critic
   rejected at the iteration cap was previously indistinguishable from a trusted
   one and could drive a real remediation.

3. **The planner is deterministic and abstaining.** `plan_remediation` emits an
   executable action only for a `validated` diagnosis with sufficient confidence,
   supporting evidence, and a *supported* fault (strict membership — no silent
   MEDIUM-risk default for unknown faults). *Why:* a weak or hallucinated
   diagnosis must not reach the authorize/approve/execute gates.

4. **Approvals are bound.** `RemediationAction` has an immutable, content-derived
   `action_id`; an `ApprovalDecision` names the `action_id`, `incident_id`,
   approver, and an expiry, and the pipeline refuses a mismatched or expired
   decision. *Why:* an unbound boolean approval could be replayed or applied to a
   different action.

### Reliability / architecture

5. **One LLM invocation path.** `LLMInvoker` centralizes rate limiting, timeout,
   and **transient-only** retry for V2/V3/V4 (previously: V2/V4 retried *all*
   exceptions; V3 had no retry or rate limiting).

6. **Durable checkpointing where it is claimed.** A file-backed SQLite saver
   (`checkpointing.py`) provides a genuinely resumable V4 graph; `InMemorySaver`
   remains for the stateless benchmark/API path. No PostgreSQL, no Kubernetes —
   SQLite only, consistent with ADR-0006 and the 8 GB budget.

7. **Honest V4 cost.** Cost is summed per invocation under the model that ran it,
   not priced at a single default model's rate (which broke the cost axis under
   cost-aware fast/strong routing).

### Evaluation integrity

8. **No answer leakage.** Architectures receive an anonymized incident id and a
   symptom-only description; the scenario title/id/explanation (which name the
   root cause) stay in the scoring path only. Pre-Phase-9 LLM accuracy numbers
   are therefore marked **pending re-measurement**, not silently kept.

9. **Failure classes are separated.** Outcomes are typed
   (`correct`/`incorrect`/`abstained`/`provider_error`/`infra_error`); accuracy is
   computed over *attempted* cells only, and infra/provider failures are recorded,
   never dropped or counted as wrong answers.

10. **Unique execution ids.** The benchmark assigns a unique per-cell incident id
    (also the V4 checkpoint thread_id), so repeated trials are independent — a
    reused id corrupts the next run via the add-reducers (verified by test).

11. **Multi-root-cause scoring.** Scenarios may declare secondary causes; scoring
    reports primary correctness plus multi-cause recall.

## Alternatives considered

- **Postgres / Redis checkpointing, Kubernetes** — rejected: violates the 8 GB /
  no-heavy-infra constraint; SQLite meets the durability need.
- **Deleting the pre-Phase-9 numbers** — rejected: they are real measurements of a
  (now-fixed) leaky setup; the honest action is to keep and clearly mark them
  until an approved re-run replaces them, per the project's evaluation-integrity
  rule.
- **LLM-based remediation eligibility** — rejected: eligibility and authorization
  must stay deterministic and outside the LLM (ADR-0005).

## Consequences / how we measure

- Every confirmed defect has a regression test; `make check` (Ruff + mypy strict +
  pytest) stays green. The safety properties are now asserted, not assumed.
- The multi-agent-advantage question (does V4 ever beat V2/V3?) is **not** settled
  here; it is deferred to Phase 10 (harder held-out incidents + repeated trials),
  built on this anonymized, leak-free harness. Results will decide the
  architecture — the benchmark will not be shaped to make V4 win.
