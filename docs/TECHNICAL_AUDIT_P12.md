# Technical Audit P12 — third independent source-code review of `7ccdcfd`

A third independent static review of commit `7ccdcfd` (Phase 11) raised 9
findings. Each was verified against the code first, then fixed with a regression
test. Status below is **post-fix**; decisions are recorded in **ADR-0012**.

| # | Finding (as raised) | Verified? | Fix | Regression test |
|---|---|---|---|---|
| 1 | Recovery deltas are not reset-aware, and latency is still the cumulative average, not fresh | Yes — a restart zeroes counters, so `post − baseline` went negative and read as "no fresh traffic"; `avg_latency_s` is dominated by pre-incident history | `RecoveryVerifier._fresh_window` is counter-reset-aware; fresh latency measured from the histogram delta (`latency_sum_s`/`latency_count`), unmeasured → `None` not `0.0` | `test_verifier_counter_reset_after_restart_counts_fresh_traffic`, `…_uses_fresh_latency_delta_not_cumulative`, `…_latency_unmeasured_without_fresh_traffic` |
| 2 | V4 critic validates only over summarized findings, not the original bounded metrics/logs | Yes — `_critic` saw `findings` + `extra_context` + hypothesis only | critic prompt now includes the original bounded `metrics_block` + `logs_block`, alongside specialist findings and re-collected evidence | `test_v4_critic_sees_original_metrics` |
| 3 | Service→evidence attribution is substring-based | Yes — `service in f"{source} {observation}"` cross-attributes overlapping names ("order" ⊂ "reorder-service") and cascade notes | `Evidence.service` structured field + `attributed_service` resolver; corroboration matches it exactly | `test_corroboration_uses_exact_service_provenance_not_substring` |
| 4 | FastAPI builds a fresh `LLMInvoker` per request | Yes — each request's `default_builder` made a new invoker + rate limiter, so concurrent requests didn't share the free-tier budget | one lazily-built shared `LLMInvoker` reused across all requests | `test_app_reuses_one_shared_invoker_across_requests` |
| 5 | Critic Boolean not strictly validated; malformed vs explicit-reject conflated | Yes — `valid: bool` coerces `1`/`"yes"`; only `drop_critic` was exercised | `valid: StrictBool`; non-bool → `{}` → UNVALIDATED (malformed), explicit `False` → REJECTED | `test_v4_non_bool_critic_is_malformed_not_rejection`, `test_v4_explicit_false_critic_is_rejected` |
| 6 | Frontend merges incomparable datasets into one benchmark table | Yes — `data.ts` id-merged pre-leak 3-scenario live rows with 100-fixture offline rows into one `architectures` table | three separate `benchmarkSets` (current offline · historical live/superseded · future live/pending), never merged; rendered as separate labeled tables | `test_frontend_keeps_benchmark_datasets_separate` |
| 7 | Failed-call latency/token/cost incomplete; zeros assumed | Partly — live-path failures recorded `latency=0`; tokens/cost hardcoded `0` as if measured | wall-clock latency captured on every failure; token/cost marked **unavailable** (`instrumentation_complete=False`) not zero; report counts unavailable separately | `test_failed_token_usage_unavailable_is_not_zero` |
| 8 | Remaining "restart idempotent" / "V4 most expensive" claims | Yes — `planner.py`, `executor.py`, `data.ts` finding card, `PROGRESS.md:169` | restart reworded "effectively idempotent *as a first response*"; V4 "slowest (not most expensive — V2 costs more)" | covered by doc review |
| 9 | Verify the SQLite interrupt-resume test and the frontend drift check genuinely work | Yes — both existed; the drift check silently returned when `report.json` absent | confirmed `test_v4_resume_after_interruption` crashes mid-graph and resumes without re-running specialists; drift check now `pytest.skip`s explicitly (never a silent pass) and asserts byte-equality when present | `test_v4_resume_after_interruption`, `test_generated_matches_report` |

## Measured deterministic results (full 100 offline DevOps fixtures, $0, no LLM)

Reproduced under the P12 code changes (seed 2026):

| Architecture | Accuracy | Service loc. | resource-exhaustion | saturation | other classes |
|---|---|---|---|---|---|
| V1 (deterministic) | **79/100** | 100% | 33% | 50% | 100% |
| V1PlusLogRules | **100/100** | 100% | 100% | 100% | 100% |

Unchanged from Phase 11 — the P12 fixes don't alter deterministic offline scoring.
The headline caveat stands: the synthetic catalog encodes ground truth as log
substrings a rule engine aces, so it cannot prove LLM value beyond known
signatures (see ADR-0011).

## Stratified subset (identical for every architecture)

`stratified_subset(build_catalog(100), 2)` → **12 cases, 2 per incident class**
across the 6 classes, id-sorted and seeded so it is byte-for-byte identical across
architectures and processes. Exposed via `--stratify N` (devops suite). This is
the subset the gated live run will use.

## Live Gemini budget (verified, revised) — NOT executed

Conservative planning limits remain **15 RPM / 250k TPM / 500 RPD** (RPD binding;
authoritative per-key value from Google AI Studio). Per-incident Gemini calls:
V1 = 0, V1PlusLogRules = 0, V3 ≈ 2, V4 ≈ 4–6, V2 ≈ 5–7, routers ≈ V1 + fractional
escalation.

| Scope | Est. Gemini calls | Fits 500 RPD? |
|---|---|---|
| Stratified 2/class = 12 incidents × {v2,v3,v4,router,router_multi}, repeats=1 | ~210–260 | yes (~15–20 min at 15 RPM) |

Deterministic archs (V1, V1PlusLogRules) run the full 100 for free.
**Not run without explicit operator approval.**
