# Technical Audit — Phase 11 (second independent review)

**Date:** 2026-11-29 · **Base:** `main@c50802e` · **Status:** all 13 findings
**verified** against the code. This records the defect, evidence, fix, and
acceptance criteria per finding. No code is changed by this document.

Severity: **P0** correctness; **P1** evaluation/architecture.

---

## P0 — Correctness

### P11-1 · V4 re-collected evidence never reaches RCA/critic prompts
- **Verified:** `_collect_evidence` fetches fresh metrics and logs but records only
  `len(logs)` ("N recent log line(s)") and a `[recollect]` finding containing the
  *critique reason*, not the data. `_root_cause`/`_critic` prompts read the
  **original** `state['metrics_block']` (never updated) and `state['findings']`
  (no new data). So reinvestigation changes tool-call counts but not the model's
  inputs — the P1-5 loop is still effectively a reworded prompt.
- **Fix:** carry a bounded, **sanitized** structured context — the actual
  re-collected metric values and a capped number of truncated log lines — into
  state and into the RCA/critic prompts (treated as untrusted; see injection
  defense in V2's system prompt). Update `metrics_block` or add a
  `recollected_context` block the prompts include.
- **Accept:** a test asserts the re-collected log *contents* (a distinctive
  token) appear in the RCA prompt on the retry pass; context is length-bounded.

### P11-2 · Missing/malformed critic output defaults to valid=True (fail-open)
- **Verified:** `_route_after_critic` and `_diagnosis_status` use
  `bool(critique.get("valid", True))`; `structured_call` returns `{}` when the
  model emits no tool call — so absent/malformed critic output is treated as
  **valid**. No Pydantic validation of structured results.
- **Fix:** fail **closed** — absent/malformed critique ⇒ not valid (do not END on
  a spurious pass; treat as unvalidated/inconclusive). Validate structured LLM
  responses with `schema.model_validate(args)`; on `ValidationError` return a
  typed "invalid output" result, never a permissive default.
- **Accept:** tests — (a) critic emits no tool call ⇒ diagnosis not VALIDATED;
  (b) malformed args ⇒ ValidationError handled as invalid, not valid.

### P11-3 · Recovery verification counts cumulative traffic, not fresh deltas
- **Verified:** `_check` uses `m.total_requests >= min_requests`, a cumulative
  counter. Pre-remediation incident traffic already satisfies it, so "fresh" is
  not actually measured in the resolution pipeline.
- **Fix:** baseline-aware deltas — capture `total_requests` (and errors) before
  remediation; require `(post - baseline) >= min_requests` of genuinely new
  traffic within a configured window; evaluate error-rate/latency over the delta.
  Configure meaningful window/sample defaults for the live demo.
- **Accept:** test — a service with ample *pre*-remediation traffic but **zero**
  post-remediation delta is `recovered=False`; delta ≥ min with healthy metrics ⇒
  `recovered=True`.

### P11-4 · Unvalidated predictions conflated with validated diagnoses
- **Verified:** `DiagnosisStatus` has no "unvalidated"; V1–V3 default to
  `VALIDATED`, i.e. "no critic rejected it" — not the same as *passing* validation.
- **Fix:** add `DiagnosisStatus.UNVALIDATED` (default for V1–V3, and for V4 when
  the critic didn't run / was malformed per P11-2). `VALIDATED` only when a critic
  explicitly approved. Remediation planner must still allow acting on
  `UNVALIDATED` (confident + evidenced) but continue to refuse `REJECTED` /
  `INCONCLUSIVE` (preserve the P0-3 safety gate).
- **Accept:** V1–V3 diagnoses are `UNVALIDATED`; a critic-approved V4 is
  `VALIDATED`; planner acts on UNVALIDATED-confident, refuses REJECTED/INCONCLUSIVE.

---

## P1 — Evaluation & architecture

### P11-5 · V3/V4 have no real log analysis
- **Verified:** V3 `_collect_evidence` reads metrics only, never logs. V4's agents
  prompt on metrics only; collected logs are discarded (P11-1). The DevOps
  catalog's signal lives in logs, so neither can use it.
- **Fix:** give V3 and V4 a bounded log-reading step (fetch + sanitize + include
  truncated lines in the analyst/RCA prompts). This is the capability under test
  for H2 (does log-reading beat metrics-only V1).
- **Accept:** with a fixture whose root cause is only in logs, V3/V4 include log
  content in a prompt; a unit test asserts it (mock model, offline).

### P11-6 · Raw vs validated accuracy not reported separately
- **Fix:** report **raw** RCA accuracy (all attempted) and **validated** RCA
  accuracy (status == VALIDATED) as distinct metrics in `ArchitectureSummary` and
  the CLI/markdown. **Accept:** both appear; a test checks they differ when some
  diagnoses are unvalidated.

### P11-7 · Multi-cause scored on service only
- **Verified:** `score_diagnosis` matches `rc.service in {h.service}`; recall only.
- **Fix:** compute precision / recall / F1 over **(service, fault_type)** pairs.
  **Accept:** test — a prediction with right service but wrong fault scores lower
  than an exact pair match; precision/recall/F1 present on the outcome/summary.

### P11-8 · No metrics+log-rule deterministic baseline
- **Verified:** V1 is metrics-only; there is no deterministic baseline that reads
  known log signatures. We cannot currently show whether LLM reasoning beats a
  strong rule engine.
- **Fix:** add `V1PlusLogRules` (or similar) — V1's metric graph-walk plus a
  deterministic log-signature matcher (e.g. `OOMKilled`→memory,
  `No space left`→error, `x509: certificate has expired`→error). Register as a new
  architecture id; it reads logs but no LLM. **Accept:** it runs the DevOps
  catalog offline ($0) and its per-class accuracy is reported alongside V1.

### P11-9 · Router evidence-sufficiency / calibration weak; confident-wrong V1
- **Verified:** `AdaptiveRouter` escalates only on low confidence / unknown fault;
  it cannot catch a **confidently incorrect** V1. Complexity in `MultiTierRouter`
  is a coarse count.
- **Fix:** add an evidence-sufficiency check (e.g. escalate when the metric
  picture is ambiguous even if V1 is "confident"; use log-signature presence as a
  signal). Add an evaluation that measures how often V1 is confidently wrong and
  whether the router escalates those. **Accept:** a test where V1 is confident but
  wrong and the router escalates; a reported "confidently-incorrect V1" count.

### P11-10 · SQLite resume semantics not actually exercised
- **Verified:** the resume test only reads `aget_state`; it never interrupts
  mid-graph and resumes execution to completion.
- **Fix:** test genuine resume — run the graph with an injected interruption
  (e.g. a node raising on first pass), then re-invoke on the same thread_id with a
  fresh saver on the same DB file and assert it **continues** (does not re-run
  completed nodes) to a correct result. **Accept:** that test passes; document the
  resume contract.

### P11-11 · Rate limiting not shared across cells/architectures
- **Verified:** `registry.invoker()` builds a fresh `LLMInvoker`/`RateLimiter`
  per call; `run_devops` rebuilds the architecture **per case**. The limiter is
  never shared, so concurrent/serial cells don't actually throttle together.
- **Fix:** a single process-wide shared `RateLimiter` (and invoker) injected into
  all architectures/cells for a benchmark run. **Accept:** a test asserts two
  architectures built in one run share the same limiter instance; spacing is
  enforced across cells.

### P11-12 · Failure metrics folded into / hidden from accuracy
- **Verified:** `error_outcome` sets latency=0, tokens=0; no completion rate,
  failed-call latency, or partial-token reporting.
- **Fix:** record (partial) latency and token usage on failed cells and report
  **completion rate** (attempted/total), **failed-call latency**, and **partial
  tokens** separately from success accuracy. **Accept:** summary exposes these;
  a test with mixed success/failure checks them.

### P11-13 · Generated dashboard data not imported by the frontend
- **Verified:** `App.tsx` imports `architectures` from hand-authored `./data`;
  `benchmark.generated.ts` is never generated/committed/imported.
- **Fix:** have the generator emit a committed artifact the app actually imports
  (e.g. `App.tsx` imports the generated rows; `data.ts` keeps only narrative), and
  a check/test that the published data matches the report. Until a post-fix report
  exists, generate from the current measured report and wire the import.
  **Accept:** the app imports generated data; a test/CI check flags drift.

---

## Evaluation deliverable (after fixes, approval-gated for live)

Stratified benchmark across all six DevOps categories including V1, the new
metrics+log-rule baseline, V2, V3, V4, and both routers. **Synthetic fixture
results stay separate from live Docker results.** Score **broad fault categories**,
not specific DevOps root-cause identification. **Negative results reported
honestly; no manufactured LangGraph advantage.**

## Estimated Gemini call budget

Verified free-tier limits and the stratified call budget are in **ADR-0011**.
Conservative planning assumption **15 RPM / 250k TPM / 500 RPD**; RPD is binding.
Recommended live scope: stratified 12 incidents (2/category), repeats=1,
**~200–260 Gemini calls** (~15–20 min). Live LLM runs are **gated**; V1 and
`V1PlusLogRules` are $0/offline.

## Resolution status (2026-11-29, branch `phase-11-hardening`)

All 13 findings **implemented with regression tests**; 190 tests pass, mypy
strict + Ruff clean. See ADR-0011.

| Finding | Status |
|---|---|
| P11-1 evidence propagation | ✅ `extra_context` into RCA/critic prompts |
| P11-2 fail-closed + strict validation | ✅ `model_validate`, explicit valid=True only |
| P11-3 fresh-delta recovery | ✅ baseline capture + delta |
| P11-4 UNVALIDATED + deterministic corroboration | ✅ status + planner gate |
| P11-5 log analysis V3/V4 | ✅ bounded log prompts |
| P11-6 raw vs validated accuracy | ✅ separate metrics |
| P11-7 (service,fault) precision/recall/F1 | ✅ pair-based |
| P11-8 metrics+log-rule baseline | ✅ `v1_log_rules` (100/100 — see honesty note) |
| P11-9 router sufficiency + confident-wrong V1 | ✅ gate + metric |
| P11-10 SQLite resume after interruption | ✅ `V4.resume` + test |
| P11-11 shared rate limiter | ✅ one invoker across cells/archs |
| P11-12 failure metrics separate | ✅ completion/failed-latency/partial-tokens |
| P11-13 generated data imported | ✅ data.ts merges generated + drift test |

**Honest finding:** the deterministic log-rule baseline solves the synthetic
catalog perfectly (100/100), so the fixtures cannot prove LLM value beyond known
signatures. Live LLM numbers are **not fabricated** and **not run** pending
approval; broad fault categories only are scored.
