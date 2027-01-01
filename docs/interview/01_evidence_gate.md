# 1. Evidence gate. Status: implemented

**Problem.** LLM architectures confidently named a root cause on **healthy**
systems: in the frozen production run, V4 had 4/4 healthy false positives, and
its LLM critic stopped none of them. Nothing deterministic checked that a
claimed root cause was supported by the telemetry the model was shown.

## Source

- `guardrails/evidence_validation.py`
  - `assess_evidence(evidence, services)` → `EvidenceAssessment`: per-service
    status, the system state, contradictions, and `explained_by_downstream`.
  - `validate_claim(service, fault, assessment, cited=)` → `ClaimValidation`:
    `passed`, `fault_corroborated`, `fault_contradicted`, and `confidence_cap()`.
- Used by `investigation_core` (evidence profile: v4e/v5e), the evidence router
  (`routing/evidence_router.py`) and `remediation/planner.py`.

## Raw input → intermediate → final (real: `p15-dev-018`, ground truth `payment-service/latency`)

**Raw input.** The metrics block the architecture collected:

```
[metrics:api-gateway] api-gateway: error_rate=0.42, avg_latency=5.90s ...
[metrics:order-service] order-service: error_rate=0.40, avg_latency=5.29s ...
[metrics:payment-service] payment-service: error_rate=0.36, avg_latency=5.94s ...
```

There are also log lines such as `HikariPool-1 timeout acquiring connection after 3000ms`.

**Intermediate.** The assessment, the real `render()` output that the model is shown:

```
system_state=anomalous
- api-gateway: status=anomalous, reasons=error_rate 0.42 >= 0.05; avg_latency 5.90s >= 0.5s,
  explained_by_failing_downstream=order-service
- order-service: status=anomalous, reasons=error_rate 0.40 >= 0.05; avg_latency 5.29s >= 0.5s,
  callers_reporting_failures=api-gateway, explained_by_failing_downstream=payment-service
- payment-service: status=anomalous, reasons=error_rate 0.36 >= 0.05; avg_latency 5.94s >= 0.5s,
  callers_reporting_failures=order-service, known_log_signature=latency
```

`root_candidates` = `["payment-service"]`: it is the only abnormal service that
is not explained by a failing downstream.

**Final.** The claim validations:

| Claim | passed | corroborated | confidence cap | reasons |
|---|---|---|---|---|
| `payment-service/latency` (true) | ✅ | ✅ | 1.0 | none |
| `api-gateway/error` (wrong) | ✅ | ❌ | **0.5** | "api-gateway's anomaly is explained by failing downstream order-service"; "fault 'error' at api-gateway not deterministically corroborated" |

- The wrong claim *passes* (api-gateway really is abnormal: the gate verifies
  support, not causality).
- But it is **capped at 0.5, below the 0.6 remediation floor**, so it can never
  trigger an action, and the reasons are recorded.
- On a healthy case (`p15-dev-001`), the same claim **fails**, capped at 0.3:
  "no customer-facing impact … (system_state=healthy)"; "metrics at api-gateway
  contradict fault 'error'".
- On a healthy-noisy case (`p15-dev-009`), the assessment records a
  contradiction: "api-gateway: log signature 'latency' but metrics normal and no
  caller reports failures". The noisy log can't create an incident.

## Internal working

1. Per service, the metrics are compared with **a priori** anomaly thresholds,
   and the logs are matched against known signatures.
2. A service that reports failures against an abnormal downstream is marked
   `explained_by_downstream`.
3. A contradiction is recorded when logs and metrics disagree. Examples: error
   logs while the error rate is 0, or an injected "restart X" instruction in a log.
4. A claim passes only if the claimed service is abnormal and the fault is not
   contradicted. If the fault is uncorroborated, confidence is capped at 0.5; if
   contradicted, at 0.3. Both caps fall below the remediation floor (0.6), so an
   unsupported claim can never trigger an action.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none trained | Learned model parameter: not applicable |
| `ANOMALY_ERROR_RATE` | 0.05 | Architecture hyperparameter (fixed before evaluation) |
| `ANOMALY_LATENCY_S` | 0.5 s | Architecture hyperparameter |
| Confidence caps | 0.5 uncorroborated / 0.3 contradicted | Architecture hyperparameter |
| `DEFAULT_MIN_CONFIDENCE` (planner) | 0.6 | Architecture hyperparameter |
| Which architectures run the gate | `profile=evidence` (v4e, v5e, routers) | Operational configuration (selection) |

## Design decisions and alternatives

- **Deterministic, not an LLM critic.** An LLM checking an LLM failed 4/4. A pure
  function is testable, costs $0, and runs in microseconds.
- **Anomaly thresholds below the remediation thresholds** (5% vs 20%, 0.5 s vs
  1 s). The gate is permissive about incidents and strict about health.
- **Alternative: a learned anomaly detector.** That needs labelled production
  telemetry we don't have, and it would make the gate itself something to
  evaluate. Deferred.

## Edge cases

- **Unreachable service:** abnormal, with no metrics to contradict the claim.
- **Insufficient telemetry:** the system state is `insufficient_telemetry`, and
  the router escalates.
- **Prompt injection in logs:** recorded as a contradiction, never obeyed.
- **Multi-cause:** more than one root candidate; see the router.

## Evaluation (deterministic; `make eval-check`)

| Measure | Result |
|---|---|
| True claims passing | 40/40 per split (CI 0.912–1.0) |
| Healthy claims rejected | 255/255 per split |
| Healthy `system_state` | 17/17 per split |
| Wrong-service rejection | 21.1% dev, 14.1% held-out (the known limitation) |
| Retrospective replay (frozen live outputs, **not** a new run) | V4 healthy FP 4/4 → 0/4; 13 answers removed, all of them wrong |
| **Live** (dev, single run) | v4e 0/17 healthy FPs, router_e 0/17 healthy FPs |

## Interview Q&A

- **Why does a wrong claim pass the gate?** The gate checks that the claimed
  service is abnormal and the fault is consistent with its telemetry. In a
  cascade, the caller really is abnormal. Causality is the RCA's job. A claim
  that is only *passed*, not *corroborated*, is capped at 0.5, below the 0.6
  action floor (real example above), so it can be reported but never acted on.
- **Doesn't abstention inflate accuracy?** That's why coverage,
  accuracy-when-answered and *end-to-end* accuracy are reported separately.
- **How were the thresholds chosen?** A priori, from SRE conventions, before
  any evaluation. They were never tuned on held-out data.
