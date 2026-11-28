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

## Scenario taxonomy (held-out, authored before measuring)

The simulator supports `latency / error / cpu / memory / crash` faults, singly or
combined across services — enough to build genuinely harder incidents without new
infrastructure. Target ~20–30 incidents (quality over a padded 50–100), each
tagged with a `class` and a `difficulty`:

1. **single-clear** — one obvious fault (baseline; expect all LLM archs to tie).
2. **soft-degradation** — latency under the downstream timeout, no failure trail
   (defeats V1's failure-walking). *Tests H1.*
3. **ambiguous / competing-hypotheses** — two plausible roots, split evidence.
   *Tests H2.*
4. **evidence-gap** — the deciding signal is in logs the first metric pass didn't
   pull; only reinvestigation recovers it. *Tests H2 (and the P1-5 loop).*
5. **multi-fault, non-masking** — two concurrent independent faults, both
   surfacing. *Tests multi-cause recall (P1-12).*
6. **resource-exhaustion** — `cpu`/`memory` faults (currently unused) producing
   degradation that looks like latency but is local. *Tests discrimination.*

Every scenario keeps the answer out of the text handed to the architecture
(anonymized id + symptom-only description, P1-9); ground truth stays in scoring.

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
- **50–100 scenarios** — not as a target; a smaller set of *distinct, honestly
  hard* incidents is more informative than padded near-duplicates.
