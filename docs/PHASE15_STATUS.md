# Phase 15: requirement tracker and completion report

Branch `phase-15-audit-enhancement`, pushed to GitHub as a stable snapshot on
2026-12-14 (not merged, not deployed). **Tests: 426 passed, 1 skipped** (the
live smoke test, opt-in). ruff, ruff format and mypy strict (99 source files)
are clean. `make eval-check` runs 4 evaluation gates and `make security-check`
runs the security tests plus a secret scan; all pass locally. The live benchmark
campaign (item 4) finished on 2026-12-22: see `benchmarks/live/PROGRESS.md`. Component
map: [`EVALUATION_INDEX.md`](EVALUATION_INDEX.md). The tables below were written
at 400 tests and are kept as recorded.

Status key: ✅ done and tested · 🟡 partial (gap stated) · ⏳ pending, needs
approval or live calls · ⏸ deferred (with reason).

## Requirement tracker

| # | Requirement | Status | Implementation | Tests / evaluation |
|---|---|---|---|---|
| 1 | Preserve historical work and results | ✅ | frozen JSONL + SHA-256; golden prompt hashes; v4/v5 untouched beside v4e/v5e | `test_frozen_benchmarks`, `test_architecture_version_freeze` |
| 2 | Live pilot v4e vs v5e (≤120 calls) | ✅ | `evaluation/pilot_p15.py` | v4e 10/10, v5e 9/9 (**n=10, not conclusive**) |
| 3 | Live dev benchmark, v4e + router_e (≤300 calls) | ✅ | `evaluation/live_batch.py`: ledger, worst-case reservation, resume, failures kept | **271/300 attempts**; see "Live dev batch" below |
| 4 | Full live benchmark incl. v5e, router_e5, held-out, repeats | ✅ | `evaluation/campaign.py` + quota gate + launchd | complete 2026-12-22; held-out router_e 51/54, V1+ 49/54, v4e 47/54, v4 30/54 |
| 5 | Remediation evaluator v2 | ✅ | `runner.classify_remediation_target` | `test_remediation_eval_v2` (11) |
| 6 | Adaptive evidence routing | ✅ | `routing/evidence_router.py`, `router_e`, `router_e5` | routing CI gate; live dev router_e 88.9% at 1.09 calls/case |
| 7 | A2A parity, lifecycle, isolation | ✅ | byte-identical prompts; typed errors; degraded findings | `test_a2a_*`, soak 240/240 |
| 8 | A2A cancellation + propagation | ✅ | `tasks/cancel` with a fresh JWT; `tasks/list` lookup for the early-cancel race | `test_a2a_cancel_trace` (4) |
| 9 | Distributed tracing / correlation IDs | 🟡 | X-Request-ID → trace_id → agent; spans with agent-side timing; Prometheus | tests above. **Gap:** no OTel exporter/collector (proposed) |
| 10 | Investigate the ~6 s v5e overhead | ✅ offline / ⏳ live split | `scripts/a2a_latency_breakdown.py` | A2A adds **75 ms p50**; the 5.9 s was summed parallel round trips including inference. The pilot's inference vs rate-wait split needs a live re-run |
| 11 | JWT + shared replay protection | ✅ | `a2a/auth.py`, `SqliteReplayCache` | `test_a2a_auth` (16), incl. an 8-process race |
| 12 | MCP client integration | ✅ | `tools/mcp_telemetry.py` | 216/216 identical; MCP CI gate; `test_mcp_client` (7) |
| 13 | Memory and retrieval | ✅ | verified-only recall; `rb-cpu`; AST leakage guard | retrieval CI gate; `test_retrieval_memory` (4). Semantic/hybrid retrieval ⏸: P@1 is already 1.0 with the true fault, over 5 documents |
| 14 | Secure remediation workflow | ✅ | `remediation/workflow.py` + API | `test_remediation_workflow` (22) |
| 15 | Remediation reliability (duplicates, concurrency, restart, crash before/after, lost response, partial recovery, expiry, unauthorized) | ✅ | intent marker, lease, `recover_interrupted`, replay | 22 tests; **at-most-once dispatch, not exactly-once** |
| 16 | API rate limiting / backpressure | ✅ (process-local) | `api/limits.py` + middleware: 429 + Retry-After, 413, 411 | `test_api_limits` (6) |
| 17 | API container | ✅ | `Dockerfile.api`, `compose.yml` profile `api` | `make api-container-smoke`: 262.8 MiB of 512, clean SIGTERM |
| 18 | Dashboard on the real backend | ✅ | `frontend/src/Console.tsx`, `api.ts`; console endpoints | `test_api_console` (8); Playwright run, 6 bugs fixed. **Gap:** live execute + recovery not shown in the browser |
| 19 | Observability + CI | ✅ | metrics (HTTP, LLM, tokens, cost, A2A phases, remediation), structured logs, `/ready` | CI: lint, types, tests, 4 eval gates, security gate, frontend job, API-container job. LLM prompt tracing (Langfuse) is optional and off by default |
| 20 | Evaluation records per component | ✅ | `EVALUATION_P15.md`: Components 1–11 plus the J sections | deterministic / retrospective / live kept separate |
| 21 | Interview walkthroughs (15 components) | ✅ | `docs/interview/` with real examples (`examples.json`) | `test_interview_examples` (6) |
| 22 | Final report | ✅ | this file | — |

## Live dev batch (Gemini `gemini-flash-lite-latest`, free tier, 1 run, dev split)

| | router_e | v4e |
|---|---|---|
| Correct / attempted | 48/54 | 43/54 |
| Accuracy among completed [95% Wilson] | **88.9%** [77.8, 94.8] | **79.6%** [67.1, 88.2] |
| End-to-end success (all attempted) | 88.9% | 79.6% |
| First-attempt end-to-end | 88.9% | **75.9%** (4 cases needed a retry) |
| Operational failures / runs | 0 / 54 | 6 / 60 (503 and connection reset) |
| Healthy false positives | 0 / 17 | 0 / 17 |
| Unsafe remediations | 0 | 0 |
| LLM calls / case | 1.09 | 3.69 |
| Tokens | 48,905 | 165,192 |
| List-price cost (free tier, $0 billed) | $0.028 | $0.086 |
| p50 / p95 latency | 0.0 s / 25.2 s | 23.3 s / 36.5 s |

- **The CIs overlap: no accuracy difference is claimed.** The supportable
  statement is "router_e was at least as accurate at about 30% of the LLM calls,
  on dev, in one run".
- The two architectures ran in different time windows, so provider load
  confounds the failure rates.
- **Budget:** 271 of 300 approved attempts, 8 failed. Retries were disabled so
  every attempt was counted. No completed case was re-billed on resume.

## Historical vs enhanced (same conditions only)

| Comparison | Before | After | Source |
|---|---|---|---|
| V4 healthy FPs (frozen live outputs, gate replayed post hoc) | 4/4 | 0/4 | `offline_eval.json` (retrospective, not a new live run) |
| Unsafe remediations, V1/V1+, dev and held-out (evaluator v1 → v2) | 2 | 0 | `offline_eval.json` |
| Routing accuracy, held-out (old rule → evidence router) | 51.9% | 74.1% | `routing_eval.json` |
| Runbook retriever ceiling P@1, held-out | 94.6% | 100% | `retrieval_eval.json` |
| V5 container under its own limit | OOM-killed on the 1st task | 240/240 tasks, 30 min stable, peak 311 MiB | `a2a_soak.json`, `EVALUATION_P15.md` |
| A2A overhead per investigation | "5.9 s" (misattributed) | 75 ms p50 / 131 ms p95, measured | `a2a_latency_breakdown.json` |

The historical 47-case production benchmark and the new 54+54 splits are kept
separate. No number from one is compared to the other.

## Architecture (current)

```
 Browser console (React/TS, :5173) ──HTTP + X-Request-ID──▶ FastAPI (:8000, container profile "api")
                                                             │  protect: size → rate (per identity) → concurrency cap
                                                             │  /diagnose /resolve /remediation/* /history /benchmarks /metrics /ready
                         ┌───────────────────────────────────┼─────────────────────────────────────┐
                         ▼                                   ▼                                     ▼
              router_e / router_e5                  RemediationWorkflow (SQLite)           DiagnosisHistory (SQLite)
   healthy ─▶ V1+ probe ─▶ llm_single ─▶ heavy      propose → approve (≠ proposer) → execute (CAS,
                                          │         intent marker) → verify; crash recovery
                         ┌────────────────┴──────────┐
                         ▼                           ▼
              v4e (in-process LangGraph)    v5e ──A2A JSON-RPC/SSE + JWT (jti)──▶ telemetry / dependency agents
                         │                                      (containers, 512 MiB, SqliteReplayCache)
                         ▼
       evidence gate (deterministic) ─▶ planner (≥0.6) ─▶ allow-list authorizer
                         │
           telemetry: direct  |  MCP client ──▶ MCP server (5 read-only tools)
                         │
                 LiteLLM ─▶ Gemini (free tier, RPM limiter) | mock (offline/CI)
```

## Local resource use (8 GB M1, Colima 2 CPU / 3 GB)

- **A2A agents:** about 290 MiB idle and 311 MiB peak each (512 MiB cap).
- **API container:** 262.8 MiB of 512 MiB.
- **Offline test suite:** about 25 s. Each evaluation takes about 5–15 s.

## Known limitations

- **Live evidence:** one run, on dev only. No held-out live run, no repeats, no
  live v5e/router_e5 on the full split.
- **A2A auth:** a shared HMAC secret, with no IdP, key rotation or mTLS. Agent
  Cards are unsigned (origin pinning mitigates this).
- **Replay store and rate limiter:** single-host / process-local.
- **API identity:** two static role keys, with no per-user identity or SSO.
- **Remediation:** simulated environment only, and HTTP execution is off by
  default. Dispatch is at-most-once; a crash mid-action yields `outcome_unknown`
  for a human to resolve.
- **Tracing:** in-process spans plus Prometheus. No OTel collector and no
  cross-process span export.
- **Calibration:** caps, not a fitted recalibration (too few answered cases).

## Remaining live-model work (needs approval)

1. Live v5e and router_e5 on dev (54 cases each; worst case 6 and 7 calls per case).
2. One final held-out run, reported once.
3. Repeats (≥3) on dev to measure nondeterminism.

## Commands

```bash
make check                      # ruff + mypy strict + pytest (offline, $0)
make eval-check                 # 4 deterministic evaluation gates
make security-check             # security tests + secret scan
make api                        # FastAPI on 127.0.0.1:8000
make console                    # Vite dev server for the console (:5173)
make api-container-smoke        # build + run the API container, probe, SIGTERM
OPSPILOT_LLM__PROVIDER=mock A2A_AGENT_RPM=0 make a2a-up   # agents offline
uv run python scripts/a2a_latency_breakdown.py            # A2A phase attribution (needs agents up)
uv run python scripts/interview_examples.py               # regenerate walkthrough examples
uv run python -m opspilot_ai.evaluation.live_batch --report   # rebuild the live report (no calls)
```
