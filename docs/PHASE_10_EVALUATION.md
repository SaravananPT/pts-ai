# Phase 10 — Evaluation Depth (methodology, pre-registered)

**Goal:** answer, with evidence, the one question the benchmark has not yet
settled: *does the multi-agent architecture (V4) ever earn its cost over the
single-agent (V2) and sequential (V3) architectures — and if so, where?*

**Honesty contract (pre-registration).** The hypotheses, scenario classes, and
success metrics below are fixed **before** any measurement. We report every
result, including nulls. We do **not** reshape scenarios, thresholds, or prompts
after seeing results to manufacture a V4 win. If V4 does not beat V2/V3 anywhere
in this scenario space, that is the finding and it stands. (Consistent with
`CLAUDE.md`: justify complexity with evidence; never fabricate results.)

Status: **methodology + machinery landed on the mock path (Phase 10 Wave 1).**
Live accuracy measurement is gated on explicit operator approval (free-tier
RPM-limited, billable-adjacent) and has **not** been run yet.

## Pre-registered hypotheses

- **H1 (V1 ceiling).** V1 (deterministic) fails incidents with no failure trail
  (soft degradation) and ambiguous/multi-root incidents. *Already observed* on
  `payment-slow-degradation`; Phase 10 adds more.
- **H2 (V4 advantage exists).** On incidents needing *cross-checking* — ambiguous
  evidence with competing hypotheses, or a correct answer that requires evidence
  the first pass didn't collect — V4's parallel specialists + critic +
  evidence-driven reinvestigation score **higher accuracy** than V2/V3.
- **H3 (V4 advantage is bounded).** On simple/known incidents V4 adds cost and
  latency with **no** accuracy gain (already observed). The net value of V4 is
  therefore conditional, not general.
- **H4 (multi-tier router dominates).** A 3-tier router that escalates to V4
  **only** on high-complexity incidents matches the best single architecture's
  accuracy at lower average cost than always-on V4 — and beats the 2-tier router
  when the scenario mix contains both simple and genuinely complex incidents.

Each hypothesis is confirmed or refuted by the measured table; H2/H4 are the ones
that could fail and must be reported honestly if they do.

## Scenario generation (reproducible, ~100+)

Hand-authoring ~100 incidents is error-prone and yields near-duplicates, so the
bulk of the suite is **generated** (`evaluation/generator.py`): a seeded sweep of
the knobs that change difficulty — root-cause service × fault type × severity
(relative to order's 3s timeout) × distractor × drive volume. Ground truth is
correct **by construction** (we label exactly the fault we inject), so there is no
manual mislabeling; every incident still hands the architecture only an anonymized
id + symptom-only description (P1-9). `generate_scenarios(100)` is deterministic
for a given seed.

Run it: `python -m opspilot_ai.evaluation --architecture <id> --suite generated
--count 100` (also `--suite core|held-out|all`). A few hand-authored *signature*
incidents live in `simulation/scenarios/held_out/` for human-readable hard cases.

Incident classes produced (tagged on every scenario; reported per-class):

1. **single-clear** — one obvious fault (baseline; expect LLM archs to tie).
2. **intermittent-error** — partial error rate (noisier than a clean 100% error).
3. **soft-degradation** — latency under the downstream timeout, no failure trail
   (defeats V1's failure-walking). *Tests H1.*
4. **cascade** — a deep fault manifesting across the chain. *Tests H1/H2.*
5. **competing-hypothesis** — a real blocking root plus a sub-threshold distractor
   on another service (red herring + latent second cause). *Tests H2 + multi-cause
   recall (P1-12).*

**Deliberately NOT generated — a documented limitation, not an omission:**
`cpu` and `memory` faults are *supported by the simulator* but produce telemetry
**indistinguishable from `latency`** (there is no CPU/memory gauge or
leak/GC signal exposed). Labeling them as a distinct `fault_type` would be
unscoreable and unfair. A "resource-exhaustion" class is therefore **deferred**
until the sim exposes a distinguishing signal (a Phase 10 follow-up: add a
`sim_cpu_seconds` / `sim_rss_bytes` gauge, then an `evidence-gap` class that needs
logs/gauges the first metric pass didn't read — which is exactly what the P1-5
reinvestigation loop is for).

## Metrics

- **Accuracy** (top-1 service AND fault) over *attempted* cells, per class.
- **Multi-cause recall** for multi-fault classes.
- **Mean latency, total cost** per architecture, per class.
- **Outcome breakdown** (correct / incorrect / abstained / provider_error /
  infra_error) — failures are never averaged into accuracy (P1-10).
- **Repeats** (`--repeats N`) with variance, since LLM output is nondeterministic.

Results are reported **broken out by scenario class**, not pooled — a V4 win on
class 3/4 that is averaged away by classes 1/2 would hide the real finding.

## Architectures under test

V1, V2, V3, V4, the 2-tier `router` (V1→escalate), and the new 3-tier
`router_multi` (V1 → V3 on simple, → V4 on complex; complexity estimated
deterministically from the free V1 probe's evidence — anomalous-service count,
cascade presence, hypothesis ambiguity). `router_multi` is a **hypothesis**: kept
only if it wins on the measured mix (H4), otherwise documented as rejected.

## What is NOT being done (and why)

- **Kubernetes / Postgres / Redis** — out: violates the 8 GB / SQLite-only
  footprint; nothing here needs them.
- **Semantic memory** — out unless a measured retrieval need justifies the
  (local, but RAM-costing) embedding model; deliberately skipped to date.

## Running the ~100-scenario suite (scale reality)

The generated suite is 100+ incidents, but each benchmark cell restarts the Docker
stack and drives live traffic, and the LLM architectures call Gemini:

- **V1** (deterministic, no LLM) can run all 100 **for free** — this is the
  honest large-N accuracy baseline and the V1-ceiling evidence for H1.
- **V2/V3/V4** at 100 scenarios × repeats is **hours** of wall-clock and will trip
  the free-tier RPM limit. The plan is a **stratified sample** (e.g. N per class)
  for the LLM archs in a single **operator-approved** live run, with V1 on the
  full 100. Numbers are not fabricated and not run until approved.
- CI stays on the `mock` provider (generation, scoring, router logic are all
  deterministically testable offline — see `tests/test_generator.py`).
