# Phase 15: requirement tracker and completion report

Branch `phase-15-audit-enhancement`, local commits only: nothing pushed, merged
or deployed. **Tests: 362 passed, 1 skipped** (the live smoke test, opt-in).
ruff, ruff format and mypy strict (85 source files) are clean, and three
evaluation CI gates pass.

Status key: ✅ done and tested · 🟡 partial · ⏳ pending, needs approval or live
calls · ⏸ deferred (with reason).

## Requirement tracker

| # | Requirement | Status | Implementation | Tests / evaluation |
|---|---|---|---|---|
| 1 | Preserve A–C work and historical results | ✅ | frozen JSONL + SHA-256; golden prompt hashes | `test_frozen_benchmarks`, `test_architecture_version_freeze` |
| 2 | Live pilot v4e vs v5e (≤120 calls) | ✅ | `evaluation/pilot_p15.py` | `benchmarks/pilot_p15/report.json`: v4e 10/10, v5e 9/9; ≤113 calls |
| 3 | Remediation evaluator fix (primary/secondary, safety vs ranking, partial recovery, incorrect remediation, versioned) | ✅ | `runner.classify_remediation_target`, `VerificationResult.outcome` | `test_remediation_eval_v2` (11) |
| 4 | Adaptive routing on evidence | ✅ offline / ⏳ live | `routing/evidence_router.py`, `router_e`, `router_e5` | `routing_eval.json` + CI gate; `test_evidence_router` (5) |
| 5 | Full architecture benchmark on equivalent conditions | ⏳ | the runner supports every architecture on dev/held-out; `--resume` bug fixed | needs a live batch (approval) |
| 6 | V5/V5e parity, A2A features | 🟡 | parity tested (byte-identical prompts); lifecycle, timeouts, failure isolation and partial results done | **not done:** A2A cancellation and distributed tracing |
| 7 | JWT + distributed replay protection | ✅ | `a2a/auth.py` (PyJWT), `SqliteReplayCache` | `test_a2a_auth` (27) incl. an 8-process race |
| 8 | MCP client integration | ✅ | `tools/mcp_telemetry.py`; stdio fixture server | `mcp_eval.json` 216/216 identical; `test_mcp_client` (7) |
| 9 | Memory and runbook retrieval | 🟡 | verified-only recall; `rb-cpu` gap fixed; retrieval evaluated | `retrieval_eval.json`, `test_retrieval_memory` (3). **Not done:** similarity scoring beyond exact service+fault (not justified at this corpus size) |
| 10 | Secure remediation workflow | ✅ | `remediation/workflow.py` + 4 API endpoints | `test_remediation_workflow` (18) |
| 11 | Backend observability | 🟡 | correlation IDs, Prometheus, readiness, structured logs; Langfuse already present | `test_api_observability` (3). **Not done:** API rate limiting, OTel spans across A2A |
| 12 | Evaluation discipline | ✅ for built components | `EVALUATION_P15.md` (definition, formula, data, command, results, failures, thresholds, limitations) | 3 CI gates (`make eval-check`) |
| 13 | Dashboard backend integration | ⏳ | the dashboard is static (generated benchmark data) | not started |
| 14 | CI/CD, compose, locking | 🟡 | CI runs lint, types, tests and evaluation gates; A2A compose hardened; uv.lock in the image | **not done:** API container image, compose profiles for API + sim + agents |
| 15 | Autonomous execution | ✅ | 9 small commits (D1 to I), regression after each | — |
| 16 | Interview docs per component | 🟡 | per-component Q&A in `EVALUATION_P15.md` (Components 1–4); D–I have results and failure analysis | **not done:** full raw-input → output walkthroughs for D–I |
| 17 | Final report | ✅ | this file | — |

## Historical vs enhanced (same conditions only)

| Comparison | Before | After | Source |
|---|---|---|---|
| V4 healthy FPs (frozen live outputs, gate replayed post hoc) | 4/4 | 0/4 | `offline_eval.json` (retrospective, not a new live run) |
| V4 overall accuracy (same replay) | 68.1% | 76.6% | as above |
| Unsafe remediations, V1/V1+, dev and held-out (evaluator v1 → v2) | 2 | 0 | `offline_eval.json` |
| Routing accuracy, held-out (old rule → evidence router) | 51.9% | 74.1% | `routing_eval.json` |
| Runbook retriever ceiling P@1, held-out | 94.6% | 100% | `retrieval_eval.json` |
| V5 container under its own limit | OOM-killed on the 1st task | 240/240 tasks, 30 min stable, peak 311 MiB | `a2a_soak.json`, watch log |
| **Live** v4e / v5e pilot (new) | — | 10/10 / 9/9 on 10 dev cases | `pilot_p15/report.json`: **n=10, not conclusive** |

The historical 47-case production benchmark and the new 54+54 splits are kept
separate. No number from one is compared to the other.

## Local resource use (8 GB M1, Colima 2 CPU / 3 GB)

- **A2A agents:** about 290 MiB idle and 311 MiB peak each, with a 512 MiB cap
  per agent; about 600 MiB for both.
- **Offline test suite:** about 19 s; the evaluations take about 5–15 s each.
- **Disk:** a parallel double build filled the host disk once; compose now
  builds the image once.

## Security limitations (known)

- **A2A authentication.** It uses a shared HMAC secret: no IdP, key rotation or
  mTLS. Agent Cards are unsigned, which origin pinning mitigates.
- **Replay store.** It is shared only across replicas on one host or a shared
  volume.
- **API keys.** There are two static keys, operator and approver; there is no
  user identity or SSO.
- **API rate limiting.** None.
- **HTTP remediation.** Execution is off by default. When on, it restarts only
  allowlisted simulated services.

## Remaining live-model requirements (need approval)

1. A live benchmark of v4e, v5e, router_e and the historical architectures on the
   **dev** split (54 cases). Worst case is about 6 calls per case per LLM
   architecture.
2. One final run on **held-out**, reported once and never used for tuning.
3. Repeats (≥3) to measure nondeterminism.

The free tier allows about 500 requests per day per model, so this is a
multi-day, resumable run (`--resume`, now fixed).

## Commands

```bash
make check                     # ruff + mypy strict + pytest (offline, $0)
make eval-check                # offline evaluation + routing CI gates
uv run python -m opspilot_ai.evaluation.mcp_eval        # MCP vs direct
uv run python -m opspilot_ai.evaluation.retrieval_eval  # runbook retrieval
OPSPILOT_LLM__PROVIDER=mock A2A_AGENT_RPM=0 make a2a-up # agents offline
uv run python scripts/a2a_soak.py --sequential 100 --concurrent 20
make api                       # FastAPI: /diagnose, /remediation/*, /metrics, /ready
python -m opspilot_ai.mcp_server --fixture-case p15-dev-018   # MCP over stdio
```
