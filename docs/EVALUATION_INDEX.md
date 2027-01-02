# OpsPilot AI: Evaluation Index (component by component)

**Purpose.** A single entry point for studying this project. For each component
it gives the problem, the original version and its weakness, the improvement,
the exact code, the tests, how it was evaluated, what was measured and what is
still missing. It links to the detailed records instead of repeating them.

- **Snapshot:** branch `phase-15-audit-enhancement`, updated 2027-01-02 with the
  finished live campaign (completed 2026-12-22).
- **Thesis:** prove when multi-agent beats single-agent or deterministic code, and
  when it does not (see [`../CLAUDE.md`](../CLAUDE.md)).
- Every number below comes from a committed report, test run or document, and the
  source is named. Where no baseline exists, this file says so.

---

## 0. How to read this file

### 0.1 Evidence classes (never mixed)

| Tag | Meaning | Supports a claim about LLM quality? |
|---|---|---|
| **[DETERMINISTIC]** | Pure-code evaluation on a versioned dataset with ground truth; reproduced exactly by a CI gate (`make eval-check`). | Yes for the deterministic component; no for an LLM. |
| **[MOCK]** | Run with the `mock` provider / offline specialist model. Proves wiring, latency of the plumbing, reliability. | **No.** |
| **[RETROSPECTIVE]** | New deterministic logic replayed over **frozen recorded** live outputs (`benchmarks/frozen/`). | Only about what the logic does to those outputs; not a new live run. |
| **[REAL-LLM]** | Live Gemini `gemini-flash-lite-latest`, free tier ($0 billed; list price reported for reference). | Yes, within the stated n, split and run count. |
| **[TEST]** | pytest pass/fail. | No; proves an invariant holds in the tested cases. |
| **[LIVE-LOCAL]** | Observed on the local Docker simulation / browser (Playwright). | No; shows the system works end to end. |
| **[PENDING]** | Harness exists and is approved; results not produced yet (live campaign). | — |
| **[NO BASELINE]** | No historical measurement of the "before" state exists. | — |

Statistics rules used throughout: 95% Wilson intervals; **overlapping CIs are not
evidence of equivalence or difference**; paired comparisons use exact McNemar
(`evaluation/live_analysis.py`); held-out is evaluated once against a frozen
configuration (`benchmarks/live/heldout_freeze.json`) and never tuned on.

### 0.2 Datasets

| Dataset | Size | Ground truth | Source |
|---|---|---|---|
| Historical production catalogue | 47 cases (Phase 13) | injected fault per case | `evaluation/production_catalog.py`; frozen live outputs `benchmarks/frozen/production_live_2026-12-01.jsonl` (+ `MANIFEST.json` SHA-256) |
| Phase 15 dev split | 54 cases (37 incident + 17 healthy) | `expected_root_cause` from the scenario definition, not from model output | `evaluation/split_catalog.py` |
| Phase 15 held-out split | 54 cases, disjoint templates incl. unseen mechanisms | same | `evaluation/split_catalog.py`; frozen before any held-out live call |
| Simulation scenarios | 9 YAML + held_out | `expected_root_cause` | `simulation/scenarios/` |

The 47-case and 54+54 results are **never compared to each other**.

### 0.3 Where the detail lives

| Document | Use it for |
|---|---|
| [`PHASE15_STATUS.md`](PHASE15_STATUS.md) | 22-item requirement tracker, live table, architecture diagram, limitations, commands |
| [`EVALUATION_P15.md`](EVALUATION_P15.md) | Components 1–18: objective, metric formulas, ground truth, expected vs actual, failure analysis |
| [`PRODUCTION_RESULTS.md`](PRODUCTION_RESULTS.md) | Historical 47-case live comparison (Phase 13) |
| [`EVALUATION.md`](EVALUATION.md) | Phases 3–8 history (V1…V4, first router) |
| [`TECHNICAL_AUDIT*.md`](TECHNICAL_AUDIT_P15.md) | Audit findings that motivated each phase |
| [`adr/`](adr/) | ADR-0001 … 0017: decision, alternatives, trade-offs |
| [`interview/`](interview/) | 15 component walkthroughs with real examples (`examples.json`) |
| [`V5_A2A.md`](V5_A2A.md) | Distributed A2A architecture |
| [`demo/REMEDIATION_DEMO.md`](demo/REMEDIATION_DEMO.md) | Live browser remediation demo, findings, reproduce steps |
| [`../benchmarks/live/PROGRESS.md`](../benchmarks/live/PROGRESS.md) | Live campaign progress (updated by the scheduler) |

### 0.4 Version history

| Stage | Commits | What happened |
|---|---|---|
| Foundations | `8fcc356`, `99bf315` | LiteLLM provider layer; breakable 3-service simulation with fault injection |
| Four architectures | `c37bc2e` V1 · `1e47311` V2 · `ee8c3cd` V3 + router · `a72da5f` V4 LangGraph | the benchmarked spectrum |
| Safe resolution, API, CI, UI | `e63921f`, `7f67fd7`, `7ec6afd`, `25569b5`, `a34c73e` | HITL remediation, FastAPI, Actions, React, SQLite memory |
| Retrieval, MCP server, tracing | `597721f`, `ffbc812`, `f5eb32e` | runbooks, MCP tool server, optional Langfuse |
| Audits / hardening (Phases 9–12) | `1691107` … `f32401a` | safety core, eval integrity, multi-tier router, fresh-delta verification, log-rule baseline (V1+) |
| Phase 13 production benchmark | `54a5af5` … `6f6a388` | 47-case catalogue, resumable live store, **measured live comparison** |
| V5 A2A | `5da27e1`, `5d25279` | distributed specialists over A2A |
| Phase 15 A–J | `ac82a30` … `1eb40d4` | evidence gate, splits, A2A hardening (OOM, JWT, replay), evidence router, workflow, MCP client, retrieval eval, observability, live dev batch, console, CI gates |
| Live campaign + demo | `a925bd8` … `daeb3f4` | quota gate, launchd scheduler, held-out freeze, MCP transport in API, verifier fix found by the live demo |

---

## 1. Architectures V1–V5 (the benchmarked spectrum)

| Field | Content |
|---|---|
| Problem | Find the root cause of a distributed incident; measure whether more agents actually help. |
| Code | `architectures/v1_deterministic.py` (V1), `v1b_log_rules.py` (V1+), `llm_single_call.py`, `v2_single_agent.py` (LangChain tool agent), `v3_sequential.py`, `v4_langgraph.py` (parallel specialists + critic, LangGraph), `v5_a2a.py` (V4 topology with specialists as remote A2A agents), `investigation_core.py` (shared V4/V5 core, evidence profile `v4e`/`v5e`), `registry.py`, `base.py`, `checkpointing.py` |
| Historical result | **[REAL-LLM, historical]** 47 cases ([`PRODUCTION_RESULTS.md`](PRODUCTION_RESULTS.md)): V1 66%, **V1+ 79%**, llm_single 68%, V3 53%, V4 68%; healthy FP V1/V1+ 0%, llm_single 25%, **V3/V4 100%**; unseen-mechanism accuracy V4 71% vs V1/V1+ 47%. Finding: the simpler architecture wins overall; V4 helps only on unseen mechanisms and pays with healthy false positives. |
| Improvement | Evidence-gated profiles `v4e`/`v5e` (§2); historical v4/v5 kept **byte-identical** beside them. |
| Phase 15 result | **[REAL-LLM]** dev, 1 run: v4e 43/54 = **79.6%** [67.1, 88.2], 0/17 healthy FP, 3.69 calls/case. Pilot v4e 10/10, v5e 9/9 (n=10, not conclusive). **[DETERMINISTIC]** V1 dev 77.8% / held-out 83.3%; V1+ dev 85.2% / held-out 90.7%. |
| Held-out result | **[REAL-LLM]** 54 cases, 1 run: router_e and router_e5 51, v4e 47, llm_single 44, v5e 44, v2 34, v5 31, original routers 31, v4 30, v3 27. **[DETERMINISTIC]** V1+ 49, V1 45. v4 vs v4e p = 0.0015; the gain is entirely on healthy cases (17/17 → 0/17 scored wrong), both solved 30/37 incidents. **Correction (2 Jan 2027):** the v4/v5 schema had no healthy option; v4 wrote "none" in 9 of the 17 and v5 in 7. Counting those as healthy, v4 scores 39 and v5 38, and v4 vs v4e is p = 0.096 (not significant). In v4e the model itself answered healthy in all 17; the gate rejected none of them, and rejected 2 answers on real incidents for citing non-existent evidence. V4e changed the schema, prompts, evidence summary and gate together, so no single cause is isolated. |
| Tests | `test_v1_deterministic` (6), `test_v1_log_rules` (3), `test_llm_single_call` (2), `test_v2_single_agent` (7), `test_v3_sequential` (2), `test_v4_langgraph` (16), `test_a2a_integration` (8), `test_architecture_version_freeze` (3) |
| ADRs | 0004 (LangGraph over CrewAI/AutoGen), 0015 (V5 A2A), 0016 |
| Limitations | Historical V2 is partial (29/47). Held-out has one live run per arch; provider-load confounding between non-interleaved runs (the campaign interleaves). |

## 2. Deterministic evidence gate

| Field | Content |
|---|---|
| Problem | Never report or act on a root cause the evidence does not support, above all on a healthy system. |
| Before | No gate: 0% healthy rejection by construction **[NO BASELINE beyond that]**. V3/V4 had 4/4 healthy FPs in the historical run; the LLM critic stopped none. |
| Code | `guardrails/evidence_validation.py`; applied in `architectures/investigation_core.py` |
| Evaluation | `evaluation/phase15_eval.py` (`evaluate_gate`), CI: `make eval-check` |
| Results | **[DETERMINISTIC]** 40/40 true claims pass (CI 0.912–1.0), **255/255** healthy claims rejected, healthy system_state 17/17, both splits. **[RETROSPECTIVE]** on frozen live outputs: V4 healthy FP 4/4 → 0/4, overall 68.1% → 76.6%; V3 53.2% → 61.7%; the gate removed 13 answers, all wrong, 0 correct lost. |
| Tests | `test_evidence_gate` (16), `test_phase15_evaluation` (10) |
| Walkthrough / ADR | [`interview/01_evidence_gate.md`](interview/01_evidence_gate.md), [`02_confidence_calibration.md`](interview/02_confidence_calibration.md); ADR-0016 |
| Limitations | Verifies support, not causality (wrong-service rejection 21.1% dev / 14.1% held-out). Confidence uses caps, not a fitted calibration. |

## 3. Adaptive routing (router → router4 → evidence router)

| Field | Content |
|---|---|
| Problem | Simple incidents must not invoke LLMs or multiple agents. |
| Before | `routing/router.py` (`router`, `router4`, `router_multi`): keyword/score rules. |
| Improvement | `routing/evidence_router.py` (`router_e` → v4e, `router_e5` → v5e): healthy check → V1+ probe confirmed by the evidence gate (if its logs are familiar) → single LLM call checked against the evidence → heavy architecture. Changed 2 Jan 2027, and again the same day after the [audit](AUDIT_2027_01.md): all results in this table are from before the audit fixes (`benchmarks/before_audit_fixes/`). |
| Latest result | **[REAL-LLM]** 200 new hard cases in two frozen sets, 1 run each, first attempt: router_e **179/200** (94 + 85), llm_single 162 (87 + 75), **[DETERMINISTIC]** V1+ 132 (64 + 68); router vs V1+ p < 0.0001, vs llm_single p = 0.0002 (`benchmarks/live/hard2_run1/`, `hard3_run1/`). Offline held-out routing accuracy 77.8%, 0 missed escalations. |
| Evaluation | `evaluation/routing_eval.py` (CI gate); live via `evaluation/live_batch.py` |
| Results | **[DETERMINISTIC]** routing accuracy held-out **51.8% → 74.1%** (dev 48.1% → 72.2%), 0 false-healthy, missed escalations 5 → 1, 0-LLM share 53.7% → 68.5% (`benchmarks/phase15/routing_eval.json`). **[REAL-LLM]** dev: router_e **48/54 = 88.9%** [77.8, 94.8] at **1.09 calls/case** vs v4e 79.6% at 3.69; exact McNemar p = 0.125, **not significant** (`benchmarks/live/analysis.json`). |
| Campaign result | **[REAL-LLM]** dev, 3 runs: router_e mean 91.4% (88.9–92.6), router_e5 92.0% (90.7–92.6), v4e 82.7% (79.6–85.2), v5e 84.6% (75.9–92.6). Held-out, 1 run: router_e **51/54 = 94.4%** [84.9, 98.1] at 1.06 calls/case; vs original router p < 0.001; vs V1+ (49/54) p = 0.63, **not significant**. |
| Tests | `test_router` (7), `test_evidence_router` (9) |
| Walkthrough / ADR | [`03_adaptive_routing.md`](interview/03_adaptive_routing.md); ADR-0010, 0017 |
| Limitations | One run per set, synthetic telemetry. The gain over V1+ is shown on deliberately hard cases only; on the 54 held-out cases it is not significant. |

## 4. LangChain / LiteLLM model layer and call accounting

| Field | Content |
|---|---|
| Code | `architectures/langchain_model.py` (`LLMInvoker`: retries, rate limiter, attempt accounting), `llm/` (provider + `quota_gate.py`), `config/settings.py` (only reader of the environment) |
| Improvement | Every attempt counted (J1); global cross-process **quota gate** (SQLite): ≥5 s spacing, ≤12 RPM, ≤200k input TPM, ≤480/Pacific day; 429/daily cap never retried; Retry-After honoured. |
| Results | **[TEST]** `test_quota_gate` (7, incl. multi-process cap race, DST day boundary), `test_provider` (9), `test_rate_limiter` (4), `test_factory` (3), `test_mock_client` (6). **[LIVE-LOCAL]** the gate refused an LLM escalation with no provider call when the day was exhausted (demo). |
| ADRs | 0001, 0002 |

## 5. A2A distributed agents (V5)

| Field | Content |
|---|---|
| Code | `a2a/agent_server.py`, `client.py`, `auth.py` (JWT + `SqliteReplayCache`), `specialists.py`, `errors.py`, `mock.py`; `Dockerfile.a2a`, `a2a-compose.yml` |
| Before → after | Container OOM-killed on the first task → **240/240** tasks, 30 min stable, peak 311 MiB of 512 **[MOCK]** (`benchmarks/phase15/a2a_soak.json`). "5.9 s A2A overhead" was summed parallel round trips incl. inference → measured **75 ms p50 / 131 ms p95** **[MOCK]** (`a2a_latency_breakdown.json`). |
| Security | JWT per call (aud/iss/exp/jti), shared replay cache (atomic across 8 processes), Agent Card origin pinning, cancellation with a fresh JWT. |
| Tests | `test_a2a_auth` (16 functions / 27 cases), `test_a2a_cancel_trace` (5), `test_a2a_integration` (8), `test_a2a_specialists` (4) |
| Walkthrough / ADR | [`04_a2a.md`](interview/04_a2a.md), [`06_jwt.md`](interview/06_jwt.md), [`07_replay_protection.md`](interview/07_replay_protection.md), [`12_tracing_cancellation.md`](interview/12_tracing_cancellation.md), [`14_docker_oom.md`](interview/14_docker_oom.md); ADR-0015, 0016 |
| Limits | Shared HMAC secret (no IdP, rotation, mTLS); unsigned Agent Cards; replay store single-host. |

## 6. MCP (server and client)

| Field | Content |
|---|---|
| Code | `mcp_server.py` (5 read-only tools), `tools/mcp_telemetry.py` (client adapter), API `telemetry_transport: "mcp"` |
| Results | **[DETERMINISTIC]** **216/216** identical diagnoses direct vs MCP (`benchmarks/phase15/mcp_eval.json`, CI gate). **[LIVE-LOCAL]** browser demo diagnosed the live simulation over MCP: 4–10 tool calls, 0 errors. |
| Tests | `test_mcp_server` (3), `test_mcp_client` (7), `test_api_console::test_mcp_transport…` |
| Walkthrough / ADR | [`05_mcp.md`](interview/05_mcp.md); ADR-0008, 0017 |

## 7. Memory and runbook retrieval

| Field | Content |
|---|---|
| Code | `memory/store.py` (verified-only recall), `knowledge/` (runbooks), AST leakage guard |
| Results | **[DETERMINISTIC]** runbook P@1 ceiling held-out **94.6% → 100%** after adding the missing CPU runbook (`retrieval_eval.json`, CI gate). |
| Tests | `test_memory` (4), `test_knowledge` (4), `test_retrieval_memory` (4) |
| Walkthrough / ADR | [`08_memory_runbooks.md`](interview/08_memory_runbooks.md); ADR-0006 |
| Limitations | Keyword retrieval over 5 documents; semantic/hybrid deferred (P@1 already 1.0 with the true fault). |

## 8. HITL remediation workflow and recovery verification

| Field | Content |
|---|---|
| Code | `remediation/planner.py`, `workflow.py`, `executor.py`; `guardrails/authorization.py`; `verification/verifier.py`; API `/remediation/*` |
| Guarantees | proposer ≠ approver, approval bound to `action_id` with expiry, allow-listed actions/targets, intent marker + lease, crash recovery, lost-response replay; **at-most-once dispatch, not exactly-once**. |
| Results | **[DETERMINISTIC]** unsafe remediations V1/V1+ dev+held-out **2 → 0** (evaluator v1 → v2). **[LIVE-LOCAL]** browser demo: fault active (502) → MCP diagnosis → proposal → operator approve 403 → execute-before-approval 409 → approver approve → restart → **recovered** on fresh traffic. |
| Fix found live | Dependants were judged on a pre-remediation delta that counted the restart's own errors forever ("partial" on a healthy system). Now cleared only by fresh clean traffic (`fd3fc8e`, 3 regression tests). |
| Tests | `test_remediation` (34), `test_remediation_workflow` (22), `test_remediation_eval_v2` (14), `test_security` (4) |
| Walkthrough / ADR | [`09_hitl_remediation.md`](interview/09_hitl_remediation.md), [`10_idempotency.md`](interview/10_idempotency.md); ADR-0005, 0017 |
| Limitations | Simulated environment only; HTTP execution off by default. Planner abstains on cumulative-counter dilution right after a fault starts (observed in demo, by design). |

## 9. API, rate limiting, console, observability, CI

| Field | Content |
|---|---|
| Code | `api/app.py`, `limits.py`, `metrics.py`, `console.py`; `observability.py`; `frontend/src/Console.tsx`; `Dockerfile.api`; `.github/workflows/ci.yml` |
| Results | **[TEST]** `test_api` (15), `test_api_limits` (6), `test_api_console` (9), `test_api_observability` (4), `test_observability` (4). **[MOCK]** API container 262.8 MiB of 512, clean SIGTERM. Local CI-equivalent run 2026-12-14: ruff, format, mypy strict (99 files), **426 passed / 1 skipped**, coverage 81%, 4 eval gates, security gate, secret scan, gitleaks: all pass. **GitHub Actions has not run on this branch's latest commits** unless shown on the branch page. |
| Walkthrough | [`13_rate_limiting.md`](interview/13_rate_limiting.md), [`15_frontend.md`](interview/15_frontend.md), [`11_evaluation_framework.md`](interview/11_evaluation_framework.md) |
| Limitations | Rate limiter process-local; two static role keys (no SSO); no OTel collector. |

## 10. Live benchmark campaign (complete)

| Field | Content |
|---|---|
| Code | `evaluation/campaign.py` (plan, lock, launchd), `live_batch.py`, `live_analysis.py`, `freeze.py`, `llm/quota_gate.py` |
| Plan | dev run 1 completion (v5e, router_e5) → historical 8 on dev → dev runs 2–3 of v4e/v5e/router_e/router_e5 → held-out run 1 of all 12, case-major interleaved. Hard ceiling 9,714 attempts; ≤480/day. |
| Status | Complete 2026-12-22; 4,234 logged attempts, 87 failed. Paired tests: [`../benchmarks/live/analysis.json`](../benchmarks/live/analysis.json) |
| Tests | `test_campaign` (10), `test_live_batch` (7), `test_pilot_and_resume` (4), `test_frozen_benchmarks` (9) |

## 11. Raw inputs, intermediate outputs, examples

- Live per-case outcomes and failures: `benchmarks/dev_live/outcomes.jsonl`, `failures.jsonl`, `ledger.json`; pilot `benchmarks/pilot_p15/` (incl. runs marked `INVALID_*` with the reason).
- Frozen historical outputs: `benchmarks/frozen/` (SHA-256 manifest).
- Deterministic eval outputs: `benchmarks/phase15/*.json`.
- Campaign raw diagnoses (as they are produced): `benchmarks/live/<split>_run<N>/raw/<arch>/<case>.json`, `case_log.jsonl`.
- Representative execution examples: [`interview/examples.json`](interview/examples.json) (regenerated by `scripts/interview_examples.py`, drift-tested).

## 12. Deferred (with reasons, see `EVALUATION_P15.md` "Deferred")

Semantic retrieval, OTel backend, cross-host rate limit and replay store, fitted
calibration, IdP / key rotation, Kubernetes, Kafka, service mesh, multi-region.
