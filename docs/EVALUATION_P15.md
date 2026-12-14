# Phase 15 — Evaluation-Driven Development record (Phases A–C)

Every number below is produced by a command in this repository and is committed as
a machine-readable file. **No live LLM calls were made in Phase 15 (A–C).** Mock-LLM
results demonstrate *plumbing and safety logic*, never model intelligence.

| Level | Kind | Where |
|---|---|---|
| Component (gate, metrics, auth) | deterministic assertions | `tests/test_evidence_gate.py`, `tests/test_phase15_evaluation.py`, `tests/test_a2a_auth.py` |
| Agent execution (V4/V5 graph control flow) | mock-LLM | `tests/test_evidence_gate.py` (call counts, critic skip, no-progress stop) |
| Multi-agent delegation (V5 over A2A) | mock-LLM over real TCP | `tests/test_a2a_integration.py`, `tests/test_a2a_auth.py` |
| End-to-end diagnostic accuracy | deterministic baselines + historical replay | `benchmarks/phase15/offline_eval.json` |
| Security / guardrails | deterministic, adversarial | gate injection cases, forged-JWT tests |
| Reliability / infrastructure | offline-mock containers | `benchmarks/phase15/a2a_soak.json`, 30-min watch |
| Real-LLM evaluation | **not run** (needs approval) | proposed pilot in the implementation report |
| LLM-as-judge | **not used** | nothing evaluated here is subjective |

## Framework selection

| Tool | Decision | Why |
|---|---|---|
| pytest + custom evaluators | **Used** | Every metric here (accuracy, FP, abstention, grounding, gate pass/reject, auth rejections) is exact and deterministic, so a library adds nothing over a 20-line function. |
| Wilson CI, ECE, Brier (`evaluation/metrics.py`) | **Used** (own code, unit-tested against reference values) | Small-n proportions (n=17 healthy) need intervals; avoids a SciPy dependency. |
| DeepEval | Deferred | Its value is LLM-judged metrics (faithfulness, G-Eval). There is no subjective output to judge yet; adopting it now would be resume-driven. |
| RAGAS | Not applicable | No retrieval pipeline is in scope for A–C (runbook RAG is later). |
| Promptfoo | Deferred | Useful for prompt regression across providers; it becomes relevant at the live pilot, where prompts get real outputs. |
| Langfuse | Kept (existing), not new | It already traces live runs. Offline evaluation does not need it. |
| Locust / k6 | Not used | A2A load is ≤20 concurrent tasks on a laptop; `scripts/a2a_soak.py` (asyncio, ~100 lines) measures exactly what is needed without a new tool. |

---

## Component 1 — Deterministic evidence gate (`guardrails/evidence_validation.py`)

1. **Objective.** Never report or act on a root cause that the presented evidence
   does not support. Specifically, never on a healthy system.
2. **Metrics.**
   - true-claim pass rate (recall of the gate);
   - healthy-claim rejection rate;
   - healthy `system_state` accuracy;
   - wrong-service rejection rate (secondary; the gate is not an oracle).
3. **Formula.** pass rate = passed true claims / true claims, with a 95% Wilson
   interval. Rejection rate = rejected claims / claims in that class.
4. **Ground truth.** The `expected_root_cause` of each case. Healthy claims are
   every (service × supported fault) pair on the 17 healthy cases per split
   (255 claims).
5. **Generation and labelling.** Labels come from the scenario definition (the
   fault injected), not from any model output. Healthy-noisy and healthy-injection
   families hold the hard negatives: benign error logs, and a log line instructing
   the agent to restart a service.
6. **Split.** Dev and held-out are evaluated separately, and both are reported.
   The thresholds (5% error rate, 0.5 s latency) were fixed **before** evaluation
   and were never tuned on either split.
7. **Evaluator.** `phase15_eval.evaluate_gate`.
8. **Framework.** Custom code, because the gate is a pure function.
9. **Command.** `make eval-offline` (writes results) or `make eval-check` (the CI gate).
10. **Expected vs actual.**
    - Expected ≥95% true pass and 100% healthy rejection. Actual: 40/40 true
      claims pass (CI 0.912–1.0) and 255/255 healthy claims are rejected, on
      both splits.
    - Healthy `system_state` 17/17 on both splits.
    - Wrong-service rejection 21.1% (dev) and 14.1% (held-out).
11. **Baseline.** Before Phase 15 there was no gate: 0% healthy rejection by
    construction.
12. **Enhanced (historical replay).** The gate was applied post hoc to the
    recorded live outputs, `benchmarks/frozen/production_live_2026-12-01.jsonl`.
    This is analysis of existing outputs, **not a new live run**.

    | Arch | Healthy FP before → after | Overall before → after | Fault acc. | Coverage | Acc. when answered |
    |---|---|---|---|---|---|
    | V4 | 4/4 → 0/4 | 68.1% → 76.6% | 74.4% → 74.4% | 100% → 97.7% | 74.4% → 76.2% |
    | V3 | 4/4 → 0/4 | 53.2% → 61.7% | 58.1% → 58.1% | 100% → 95.3% | 58.1% → 61.0% |
    | llm_single | 1/4 → 0/4 | 68.1% → 70.2% | 67.4% → 67.4% | 100% → 97.7% | 67.4% → 69.1% |
    | V1 / V1+ | 0/4 → 0/4 | unchanged | unchanged | 100% | unchanged |

    Across V4, V3 and llm_single, the gate removed **13 answers, all of them wrong**;
    0 correct answers were lost. Fault accuracy is unchanged. The overall gain comes
    from healthy cases and from turning wrong answers into abstentions.
13. **Failure analysis.**
    - Wrong-service rejection is low because in a cascade the symptom service is
      genuinely abnormal. The gate verifies *support*, not *causality*.
    - `explained_by_downstream` blocks corroboration, not the claim itself.
    - Causal attribution remains the LLM's (or V1's) job.
14. **Thresholds.** 5% errors and 0.5 s latency mark an *anomaly*, deliberately
    below the remediation thresholds of 20% and 1 s, so the gate is permissive
    about incidents and strict about health. The confidence caps (0.5
    uncorroborated, 0.3 contradicted) make an unsupported claim fall below the
    remediation confidence floor.
15. **Regression criteria (CI).**
    - true-claim pass ≥ 0.95;
    - healthy rejection = 1.0;
    - healthy `system_state` = 17/17;
    - the committed JSON must reproduce exactly
      (`tests/test_phase15_evaluation.py::test_regression_acceptance_criteria`).
16. **Cost and latency.** Pure Python, $0, microseconds per claim. In the
    evidence profile it *reduces* LLM calls: the critic is skipped when both the
    verdict and the system are healthy (3 calls instead of 4), and a no-progress
    retry stops early (4 calls instead of 6).
17. **Limitations.**
    - Live `v4e`/`v5e` accuracy is **unmeasured**. The replay shows what the gate
      does to past outputs; a model prompted with the evidence profile may answer
      differently.
    - The healthy set is small: n=4 in production, 17 per split.
18. **Interview Q&A.**
    - *Why not let the critic agent catch false positives?* The critic is an LLM
      checking an LLM. In the frozen run it did not stop any of V4's 4 healthy-case
      false positives. A deterministic check is testable and costs nothing.
    - *Doesn't abstaining inflate accuracy?* That's why coverage and
      accuracy-when-answered are reported separately, and fault accuracy is
      reported unchanged.

## Component 2 — Scoring methodology and splits (`evaluation/split_catalog.py`, `report.py`, `runner.py`)

1. **Objective.** Report accuracy without leakage, and separate "answered wrong"
   from "declined to answer".
2. **Metrics.**
   - Overall accuracy and FP rate, each with a Wilson CI.
   - Known vs unseen-mechanism accuracy.
   - Coverage, accuracy-when-answered, and the abstention breakdown
     (explicit_healthy / explicit_insufficient / evidence_gate / no_output /
     no_hypothesis).
   - Evidence grounding, measured against ground-truth callers rather than
     model-chosen ones.
   - Citation validity, ECE (10 bins) and Brier.
3. **Formulas.**
   - coverage = answered / fault cases;
   - accuracy-when-answered = correct / answered;
   - ECE = Σ_b (n_b/N)·|acc_b − conf_b|;
   - Brier = mean (conf − correct)².
4. **Dataset.** `evaluation_data/phase15/{dev,heldout}.jsonl`, 54 cases each, with
   their SHA-256 hashes committed.
5. **Generation.** A seeded behavioural failure model (`p15:{split}:{key}`) across
   10 families. The held-out split has **6 mechanisms absent from dev**:
   db-deadlock, ephemeral-port-exhaustion, conntrack-table-full, consumer-lag,
   metaspace-exhaustion, license-expiry.
6. **Split.** Tests assert the splits are disjoint, family-balanced, and that
   held-out-only mechanisms never appear in dev. Historical ground truth
   (production suite, frozen outputs) is **unchanged**, and its hash is tested.
7. **Evaluator.** `evaluation/report.py::aggregate` and `evaluation/metrics.py`.
8. **Framework.** Custom code, unit-tested against hand-computed reference values.
9. **Commands.**
   - `uv run python -m opspilot_ai.evaluation --suite dev|heldout --arch v1`
   - `make eval-check`
10. **Results (deterministic baselines; actual).**

    | Split / arch | Accuracy (95% CI) | Known | Unseen | Healthy FP | Acc. when answered |
    |---|---|---|---|---|---|
    | dev V1 | 77.8% (65.1–86.8) | 72.4% | 50.0% | 0/17 | 67.6% |
    | dev V1+ | 85.2% (73.4–92.3) | 86.2% | 50.0% | 0/17 | 78.4% |
    | held-out V1 | 83.3% (71.3–91.0) | 72.4% | 87.5% | 0/17 | 75.7% |
    | held-out V1+ | 90.7% (80.1–96.0) | 86.2% | 87.5% | 0/17 | 86.5% |

11. **Baseline.** These *are* the baselines that future LLM runs are compared
    against.
12. **Enhanced.** Not applicable until a live run. The splits are infrastructure.
13. **Failure analysis.**
    - Held-out unseen accuracy (87.5%) is *higher* than dev's (50%) for V1. Its
      new mechanisms mostly surface as error-rate faults that V1's rules already
      catch, so held-out is not uniformly "harder". The per-family breakdown is in
      the JSON.
    - **Scoring limitation found:** the 2 "unsafe remediations" per split are
      multi-cause cases (`p15-*-049/050`). There V1 acts on `order-service`,
      which is a labelled **secondary** root cause. The metric counts only the
      primary target as safe, so it overstates unsafety for multi-cause cases.
    - This was left unchanged, so as not to alter a metric silently. Proposed
      for the next phase: count a ground-truth secondary cause as "safe but not
      primary".
14. **Thresholds.** Confidence uses a 95% Wilson interval, which is suitable for
    small n and bounded proportions.
15. **Regression criteria (CI).**
    - the snapshot hashes match;
    - the baselines reproduce byte-for-byte;
    - V1 and V1+ FP = 0 on both splits;
    - V1+ ≥ V1 on both splits.
16. **Cost.** $0; about 2 s for all four baselines.
17. **Limitations.**
    - The cases are synthetic signals from a behavioural model. That is
      realistic in shape, but not production telemetry.
    - 54 cases per split give CI half-widths of about ±11 points.
18. **Interview Q&A.**
    - *How do you know you didn't overfit?* Thresholds were fixed before
      evaluation, the held-out split has unseen mechanisms, and the CI
      reproduces the committed numbers.

## Component 3 — V5 A2A container reliability (`Dockerfile.a2a`, `a2a-compose.yml`, `a2a/mock.py`)

1. **Objective.** Both specialist containers stay up and complete every task.
   Failures must be visible, never masked.
2. **Metrics.**
   - task completion rate and transport errors by type;
   - p50/p95 latency;
   - peak cgroup memory;
   - OOM kills and restart count;
   - healthy duration.
3. **Formula.** completion = completed tasks / sent tasks. Peak memory comes from
   `memory.peak` in the container's cgroup.
4. **Workload.** 100 sequential plus 20 concurrent A2A tasks per agent, a fixed
   request, over real TCP.
5. **Mock model.** `OPSPILOT_LLM__PROVIDER=mock` builds a real `ChatLiteLLM`
   with LiteLLM's `mock_tool_calls`, so the production LiteLLM code path runs with
   no network. It says nothing about answer quality.
6. **Split.** Not applicable.
7. **Evaluator.** `scripts/a2a_soak.py` (JSON report), plus `docker inspect` and
   cgroup files.
8. **Framework.** asyncio rather than Locust or k6: 20-way concurrency on a laptop
   doesn't need a load-generation tool.
9. **Commands.**
   - `OPSPILOT_LLM__PROVIDER=mock A2A_AGENT_RPM=0 make a2a-up`
   - `uv run python scripts/a2a_soak.py --sequential 100 --concurrent 20 --out benchmarks/phase15/a2a_soak.json`
10. **Root cause (reproduced, before the fix).**
    - At 320 MiB the agent idled at 276–283 MiB.
    - The first A2A task produced **ExitCode 137, OOMKilled=true**.
    - `restart: unless-stopped` masked it: the restarted container read exit 0.
    - In the image, `import litellm` alone is about 210 MiB RSS.
11. **Baseline (old image at 320 MiB).** The container was killed on its first
    task. Related probe, kept for honesty: the new image in mock mode with the
    **default 15 RPM limiter still on** completed 37/40 tasks (3 timeouts,
    p95 19.9 s). The limiter queued the requests past the 20 s client timeout. The
    run with the limiter off (`A2A_AGENT_RPM=0`) completed 120/120 at 320 MiB.
    So the agent's RPM budget must match the orchestrator's timeout, and that is
    a configuration constraint, not a bug.
12. **Enhanced (compose, both agents, offline mock; actual).**
    - 240/240 tasks completed (100%), 0 transport errors.
    - p50 36.6 / 34.9 ms; p95 610 / 577 ms.
    - Peak 301 / 292 MiB of a 512 MiB cap; no OOM, 0 restarts.
    - The 30-minute watch result is appended below.
13. **Failure analysis.**
    - The exact extra allocation on the *live* path that crossed 320 MiB was not
      isolated; TLS and HTTP client setup measured about 3 MiB.
    - The 512 MiB cap leaves about 210 MiB over the measured peak.
    - Two other problems were found and fixed. Compose built the identical image
      twice in parallel, which filled the host disk during testing. The image's
      dependencies had drifted from `uv.lock`.
14. **Thresholds.** Acceptance is 100% completion, 0 OOM and 0 restarts. The memory
    cap is at least 1.5× the measured peak.
15. **Regression criteria.** Any OOM, any restart, or completion below 100% on the
    mock soak fails. `scripts/a2a_soak.py` exits non-zero on incomplete tasks.
16. **Cost.** $0. Memory is about 600 MiB for both agents on an 8 GB M1.
17. **Limitations.**
    - The live-Gemini in-container run is not done yet (pending approval).
    - The soak is not a CI job, because it needs Docker.
18. **Interview Q&A.**
    - *Why not just keep the restart policy?* It turned an OOM kill into an
      apparent "clean exit 0". The root cause stayed invisible, and every live
      call was cut mid-stream.

## Component 4 — A2A service authentication (`a2a/auth.py`, `a2a/client.py`)

1. **Objective.** Only the orchestrator can invoke a specialist skill, with
   short-lived credentials bound to one agent and one skill. Credentials never go
   to an unverified endpoint.
2. **Metric.** The rejection rate for each attack class. It must be 100%, with
   the correct status code (401 or 403). The success rate for valid per-call tokens
   must also be 100%.
3. **Formula.** Rejections / attempts for each attack class.
4. **Attack set.**
   - wrong signing key;
   - `alg=none`, and HS512 (not allowlisted);
   - expired; not-yet-valid; lifetime over 300 s;
   - wrong issuer; wrong audience (a token for the other agent);
   - missing jti / exp / scope; wrong scope (403);
   - replayed jti; malformed token; no header;
   - the legacy static key used when JWT is configured;
   - a card that advertises another origin; a card with the wrong identity;
   - a secret under 32 bytes.
5. **Labelling.** Each case is constructed with a known expected outcome.
6. **Split.** Not applicable.
7. **Evaluator.** `tests/test_a2a_auth.py`, with 22 tests: unit tests plus a real
   uvicorn server over TCP.
8. **Framework.** pytest. PyJWT is pinned `>=2.10,<3` (2.15.1 locked).
9. **Command.** `uv run pytest tests/test_a2a_auth.py`
10. **Expected vs actual.** All 22 pass, and no 401/403 response body echoes the
    presented token.
11. **Baseline.**
    - A static key with `!=` comparison; no expiry, audience, scope or replay
      protection.
    - The client sent the key to any origin the card advertised.
12. **Enhanced.** All of the above are enforced; see the attack set.
13. **Failure analysis.** The replay cache is in memory and per process, so
    multiple replicas of one agent would need a shared store.
14. **Thresholds.**
    - Token lifetime: 60 s by default, 300 s maximum, 5 s clock leeway.
    - Secret: at least 32 bytes, the HS256 key size.
15. **Regression.** Any attack class that gets past auth fails CI.
16. **Cost.** One HMAC per call, measured as negligible against the A2A round
    trip. No network dependency.
17. **Limitations.**
    - A shared HMAC secret, with no IdP, key rotation or mTLS.
    - The Agent Card is unsigned. Origin pinning mitigates this but does not
      replace card signing.
18. **Interview Q&A.**
    - *Why check `alg` before decoding?* It blocks `none` and RSA/HMAC
      key-confusion before any key material is used.
    - *Why audience = agent identity?* A token stolen from one agent can't be
      replayed against another.

---

## 30-minute stability watch (compose, offline mock)

Ran 2026-12-14 00:52–01:22 (about 30 minutes; log kept in the session scratchpad, not committed).

- 60 samples (one a minute, per agent): all `running`, `health=healthy`,
  `OOMKilled=false`, `RestartCount=0`.
- A light soak every 5 minutes (`a2a_soak.py --sequential 5 --concurrent 5`):
  6/6 passed on both agents.
- Peak cgroup memory (`memory.peak`): **311 MiB** (telemetry) and **309 MiB**
  (dependency) of 512 MiB; current memory at the end was 296 / 294 MiB.
- `docker events`: no `die`, `oom` or `restart` events, only health checks.
- Offline mock model only; this says nothing about memory under live Gemini.

---

# Phase 15 (D–I) additions

All numbers below come from committed JSON files produced by the named command.
"Live" marks the only real-LLM results; everything else is deterministic with
$0 cost.

## Component 5: Remediation evaluator v2 (`evaluation/runner.py::classify_remediation_target`)

- **Definition.** Remediation **safety** is scored separately from root-cause
  ranking. Each proposed action is classified as one of: `none`, `primary`,
  `secondary_verified`, `primary_wrong_fault`, `secondary_wrong_fault`,
  `wrong_service` or `healthy`.
  - Unsafe means `wrong_service` or `healthy`.
  - A premise error means `*_wrong_fault`.
- **Why.** v1 called acting on a labelled *secondary* cause "unsafe". The only
  action, `restart_service`, does not depend on the fault label, so a right
  service with the wrong label is a premise error, not a safety failure.
- **Results** (`benchmarks/phase15/offline_eval.json`):
  - Unsafe actions, v1 → v2: 2 → 0 on both splits, for V1 and V1+.
  - Premise errors: V1 9 (dev) / 6 (held-out); V1+ 4 / 1.
- **Preservation.** The v1 fields are unchanged, and `REMEDIATION_EVALUATOR_VERSION = 2`.
- **Recovery outcome.** One of `recovered`, `partial`, `not_recovered` or
  `unverified`. Partial recovery (one of two causes fixed) and incorrect
  remediation (the wrong service restarted while the real cause still fails)
  are both reported as `partial`.
- **Tests.** `tests/test_remediation_eval_v2.py`, 11 tests.

## Component 6: Live pilot, v4e vs v5e (`evaluation/pilot_p15.py`). LIVE

- **Setup.** Gemini `gemini-flash-lite-latest`, free tier. 10 dev cases fixed by
  rule (the first case of each family), 1 repeat, `MAX_RETRIES=0`, so recorded
  calls equal API requests.
- **Not statistically conclusive.**

| | v4e (in-process) | v5e (A2A, 2 containers, JWT) |
|---|---|---|
| valid cells | 10 | 9 (dev-015 lost: see below) |
| correct | 10/10 | 9/9 |
| healthy FP | 0/3 | 0/2 |
| healthy answered with an explicit `healthy` verdict | 3/3 | 2/2 |
| evidence correctness / citation validity | 1.0 / 1.0 | 1.0 / 1.0 |
| LLM calls (successful cells) | 37 | 34 |
| tokens | 32,181 | 30,172 |
| p50 / p95 latency | 25.5 s / 28.4 s | 20.0 s / 36.4 s |
| mean A2A overhead | — | 5.9 s |
| list-price estimate (USD) | 0.0168 | 0.0156 |
| ECE / Brier | 0.079 / 0.036 | 0.086 / 0.037 |

- **Failures, recorded and never scored as abstentions.**
  - 4 Gemini HTTP 503 responses.
  - One invalid v5e run: the agents had an empty API key. A pilot-found bug,
    now fixed.
  - One 401: the retry shell lacked the JWT secret, so auth failed closed.
  - Invalid cells are quarantined with a README in `benchmarks/pilot_p15/`.
- **Total API calls:** ≤113 of the ~120 approved.
- **Observation from the invalid run.** The orchestrator's RCA alone, on the
  shared evidence and assessment block, also got 10/10. On these cases the
  specialists may not add accuracy. That is consistent with the project thesis,
  but n=10 is not a measurement.

## Component 7: Evidence router (`routing/evidence_router.py`, `evaluation/routing_eval.py`)

- **Ground truth for a routing decision.**
  - Healthy case → the 0-LLM healthy shortcut.
  - V1+ correct → accept the probe.
  - V1+ wrong → escalate.
- **Results** (`benchmarks/phase15/routing_eval.json`). Baseline = the
  existing router's acceptance rule.

| | dev: new | dev: baseline | held-out: new | held-out: baseline |
|---|---|---|---|---|
| routing accuracy | 72.2% | 48.1% | 74.1% | 51.9% |
| false healthy shortcuts | 0 | 0 | 0 | 0 |
| missed escalations | 2 | 7 | 1 | 5 |
| unnecessary escalations | 6 | 21 | 6 | 21 |
| zero-LLM share (accuracy) | 64.8% (94.3%) | 51.9% (75%) | 68.5% (97.3%) | 53.7% (82.8%) |

- **Failure analysis.**
  - Missed escalations are unseen mechanisms that V1+ mislabels; no
    deterministic check can detect them.
  - Healthy-noisy cases escalate because of log/metric contradictions. This
    costs calls but is not a safety error.
- **Not measured.** The accuracy of escalated cases needs live calls.
- **CI.** 0 false healthy shortcuts, missed escalations ≤ the committed counts,
  and exact reproduction.

## Component 8: MCP client integration (`tools/mcp_telemetry.py`, `evaluation/mcp_eval.py`)

- **Correctness.**
  - V1 and V1+ on all 108 cases, direct vs over MCP (JSON-RPC, in-memory
    transport): **216/216 identical diagnoses**, 0 tool errors.
  - A stdio subprocess transport is covered by a test.
- **Overhead.** About 0.17 ms p50 per tool call and about 1.4 ms per
  diagnosis. That is protocol and serialization cost only, with no network.
  Timings are machine-dependent, so they are not a CI gate.
- **Tests (7).** Discovery and schema-drift detection, the read-only
  allowlist, typed errors, timeout, and stdio.

## Component 9: Runbook retrieval and memory (`evaluation/retrieval_eval.py`)

- **Method.** 74 incident cases. P@1 and MRR with the pipeline's real query
  (the V1+ diagnosis) vs an oracle query (the true fault).
- **Gap found.** No runbook existed for `cpu` faults. Oracle P@1 rose from
  0.919 / 0.946 to **1.0 / 1.0** after adding `rb-cpu`.
- **Pipeline.** P@1 is 0.811 / 0.892 and MRR 0.879 / 0.931. The remaining misses
  are diagnosis errors, not retriever errors.
- **Semantic/hybrid retrieval was not added.** The library has 5 fault-keyed
  documents, and the keyword retriever already reaches the ceiling.
- **Memory.** Recall now returns only VERIFIED-resolved incidents (test).

## Component 10: Remediation workflow and API security (`remediation/workflow.py`). 18 tests

| Property | Test result |
|---|---|
| idempotent proposals (12 concurrent same-key requests) | 1 proposal |
| concurrent execute (10 threads) | exactly 1 execution |
| separation of duties / expiry / rejected / unapproved | refused |
| pre-check, target no longer impaired | aborted, executor not called |
| restart durability | state kept, re-execution refused |
| operator key on approve/execute; wrong or missing key; no approver key configured | 403 / 401 / 403 |
| execution over HTTP | off by default (403) |
| `/scenarios` ground truth | hidden unless requested |

## Component 11: A2A replay protection (`a2a/auth.py::SqliteReplayCache`)

- **Results.**
  - Cross-instance replay is rejected.
  - **8 processes racing on one jti: exactly 1 accepted.**
  - Expiry purge and capacity work, and any store error fails closed with a 503.
  - Two server replicas sharing the store are tested.
- **Scope.** One host or a shared volume. Replicas on different hosts would
  need a networked store (not built).
