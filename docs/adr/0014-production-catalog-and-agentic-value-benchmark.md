# ADR-0014 — Production incident catalogue & agentic-value benchmark

**Status:** Accepted (2026-12-01)
**Context:** `v1_log_rules` scores 100/100 on the DevOps catalog because that
suite encodes ground truth as a known log substring. It therefore cannot answer
the project's central question — *when does agentic AI add value beyond strong
deterministic automation or a single LLM call?* This phase adds a behavioural,
production-like incident catalogue, a non-agentic single-call LLM control, and
the metrics needed to answer the question honestly. Shipped with regression tests,
mypy-strict, Ruff, 236 passing tests, and a green frontend drift check. No new
framework; existing architectures and tests preserved.

## Decisions

1. **Behavioural signal model** (`evaluation/failure_model.py`). Telemetry is
   *derived* from a failure mechanism (sampled error/latency with a lognormal
   tail, cascade propagation, benign noise, telemetry gaps, varied log corpora)
   rather than a pasted keyword. Seeded → reproducible. Reused by the catalogue
   and served by the existing offline `FixtureTelemetry`.

2. **Fair held-out set, not signature-dodging.** Held-out mechanisms are realistic
   production failures with varied wording; they are explicitly **not** engineered
   to avoid `tools/signatures.py`. (Supersedes the Phase-12 novel-signature design
   goal for the new suite; the curated `challenge` suite is unchanged.)

3. **Mechanism vs symptom** separated on every case (`DevOpsCase.mechanism` +
   `expected_root_cause.fault_type`). Symptom is scored; mechanism is reported as
   taxonomy (the architectures' output contract is symptom-level).

4. **Non-agentic single-call baseline** (`architectures/llm_single_call.py`, id
   `llm_single`). Deterministic evidence collection (same surface as V3) + ONE
   structured LLM call, no tools, no loop. The control that isolates whether
   agentic reasoning is necessary vs a single call over the same evidence.

5. **New metrics** (`runner.py`, `report.py`): fault-only accuracy, false-positive
   rate (over healthy cases), abstention rate, **evidence correctness = the cited
   evidence SUPPORTS the prediction** (reuses `planner.evidence_corroborates`, not
   mere right-service attribution), remediation eligibility + **safety** (never
   acts on a healthy system or the wrong service), mean tokens, per-mechanism
   accuracy. Healthy cases score abstention as correct and any hypothesis as a
   false positive.

6. **Historical preservation.** The 100-case DevOps catalog and its results are
   untouched (`--suite devops`, still V1 79 / V1+ 100). The behavioural suite is
   separate (`--suite production`) and reported separately.

7. **Live-sim behavioural faults** (`simulation`): a real bounded-semaphore
   pool/thread exhaustion and a real capped-tmpfs disk-fill — genuine queueing,
   timeouts and ENOSPC, **explicitly labeled behavioural approximations**, not
   real infra failures. New scenarios incl. a healthy baseline. A 16 MB tmpfs caps
   blast radius; no new containers (8 GB M1 safe).

## Alternatives considered
- *Regenerate the DevOps catalog behaviourally* — rejected: destroys a preserved
  reference and its results. Added a separate suite instead.
- *Full behavioural live sim (Postgres/Redis/Envoy/CoreDNS)* — rejected: real
  infra, heavy on an 8 GB M1, violates the no-infra constraint. Those mechanisms
  are fixture-modelled and labeled.
- *Engineer held-out logs to defeat the signature table* — rejected as unfair; the
  review explicitly required realistic held-out mechanisms.

## Measured result so far ($0, deterministic)
Production suite (47 cases): V1 66%, V1+ 79%. V1+'s advantage is entirely on known
mechanisms (96%); on unseen mechanisms both score 47%. Healthy false-positive rate
0%; 2 unsafe remediations each on misdiagnosed fault cases. The live LLM comparison
(incl. `llm_single`) that answers the research question is GATED pending approval.

## Failure behavior & verification
`make check` green. Tests: `test_failure_model`, `test_production_catalog`
(coverage + no-leakage + mechanism/symptom), `test_llm_single_call`,
`test_evaluation_phase13` (healthy/FP/evidence/remediation-safety + aggregate),
`tests/sim/test_faults` (pool contention + disk ENOSPC + cleanup).
