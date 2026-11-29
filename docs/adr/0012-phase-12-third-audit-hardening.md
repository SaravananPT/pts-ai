# ADR-0012 — Phase 12: third-audit correctness & presentation hardening

**Status:** Accepted (2026-11-29)
**Context:** a third independent static review of `7ccdcfd` raised 9 findings
(`docs/TECHNICAL_AUDIT_P12.md`), all verified against the code. This records the
decisions; every fix shipped with a regression test, strict mypy, Ruff, pytest,
and a passing frontend build.

## Decisions

### Correctness (recovery, evidence, validation)
1. **Reset-aware recovery + fresh latency.** `RecoveryVerifier` now treats a
   below-baseline counter as a restart-induced reset (the post-restart counters
   *are* the fresh window), and measures fresh latency from the histogram delta
   (`latency_sum_s`/`latency_count`). Latency with no completed fresh request is
   reported as unmeasured (`None`), never 0.0. `ServiceMetrics` carries the
   cumulative histogram components so the delta is possible.
2. **Critic sees primary evidence.** V4's critic validates against the original
   bounded metrics + logs the RCA saw — not only the specialists' summarized
   findings — plus any re-collected evidence.
3. **Exact structured service provenance.** `Evidence` gains a `service` field and
   an `attributed_service` resolver (explicit field → `data['service']` →
   `kind:service` source tail). Corroboration matches it exactly; substring
   containment of a service name in free text is gone.
4. **One shared invoker in the API.** `create_app` builds a single `LLMInvoker`
   (and rate limiter) lazily and reuses it across all requests, so concurrent
   requests share one process-wide free-tier budget.
5. **Strict Boolean critic verdict.** `_Critique.valid` is `StrictBool`: a
   non-boolean fails validation → `{}` → fail-closed UNVALIDATED (malformed),
   deliberately distinct from a well-formed `valid=False` → REJECTED.

### Evaluation & presentation
6. **Separate, never-merged benchmark datasets.** The frontend exposes three
   labeled `benchmarkSets` — current offline fixtures, a superseded historical
   live run, and the pending live run (empty) — each in its own table. The old
   id-merge of incomparable live + offline numbers into one `architectures` table
   is removed.
7. **Complete failed-call instrumentation, unavailable ≠ zero.** Wall-clock
   latency is captured on every failure path (observable); token/cost usage that
   cannot be observed after an exception is marked
   `instrumentation_complete=False` and counted as unavailable, never summed as a
   measured zero.
8. **Documentation truth.** "restart is idempotent" → "effectively idempotent *as
   a first response*" (planner, executor); the last "V4 most expensive" claims
   (frontend finding card, `PROGRESS.md`) corrected to "slowest — V2 costs more".
9. **Verified regression tests.** Confirmed the SQLite interrupt-and-resume test
   genuinely crashes mid-graph and resumes without re-running completed nodes, and
   that the generated-frontend drift check asserts byte-equality to
   `benchmarks/report.json` (and `pytest.skip`s explicitly rather than passing
   silently when no report is checked out).

### Stratified comparison set
`stratified_subset` + `--stratify N` produce ONE class-balanced, seeded,
id-sorted subset (12 incidents = 2/class) that is byte-for-byte identical for
every architecture — the fair comparison set for the gated live run.

## Measured (unchanged, reproduced under P12)
V1 = 79/100, V1PlusLogRules = 100/100 on the full 100 offline fixtures ($0, no
LLM). The P12 changes do not affect deterministic offline scoring.

## Live run
Still **gated**. Revised budget (stratified 12 × 5 LLM archs, repeats=1) ≈
210–260 Gemini calls, within 15 RPM / 250k TPM / 500 RPD (~15–20 min). Not run
without explicit operator approval.

## Alternatives considered
- **Clamping the restart reset delta to 0** (status quo) — rejected: it hides a
  genuine recovery behind "no fresh traffic".
- **Merging offline + live rows with a footnote** — rejected: incomparable data
  in one table misleads regardless of caption; separate tables are the only
  honest presentation.
- **Recording failed-call tokens/cost as 0** — rejected: conflates "measured
  zero" with "not observable", biasing failure-cost analysis downward.
