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

## The DevOps incident catalog (100 cases, offline fixtures)

The live 3-service simulator can only *produce* latency/error/crash, and its
metrics can't tell an OOM kill from a cert error. So the realistic 100-scenario
evaluation is a **fixture dataset** (`evaluation/devops_catalog.py`): each case
carries synthetic per-service metrics **and log lines** encoding a real DevOps
failure's signature, scored **offline** (no Docker, deterministic, reproducible
by seed). Ground truth is correct **by construction**; the architecture still
receives only an anonymized id + symptom-only description (P1-9).

Why this is the right test: the DevOps-specific signal lives in the **logs**
(`OOMKilled`, `x509: certificate has expired`, `No space left on device`,
`HikariPool: timeout acquiring connection`). Metrics alone are ambiguous — so the
catalog directly measures whether log-reading LLM agents (V2/V3/V4) beat
metrics-only V1 (H2). Run it: `make bench ARCH=<id> SUITE=devops` (V1 is free).

20 failure-mode templates across 6 groups, expanded to 100 cases
(templates × root service × severity):

| Group | Failure modes |
|---|---|
| resource-exhaustion | oom-kill, memory-leak, cpu-saturation, disk-full, fd-exhaustion |
| config-and-security | cert-expiry, tls-handshake, config-error, secret-rotation, clock-skew |
| network | dns-failure, network-partition, dependency-outage |
| traffic | rate-limit, thundering-herd, cache-stampede |
| saturation | conn-pool-exhaustion, slow-query |
| deploy | deploy-regression, bad-migration |

### Measured baseline — V1 on all 100 (real, $0, 2026-11-29)

V1 is deterministic and reads only metrics, so this is honest large-N evidence
for the V1 ceiling (H1). **No LLM, no Docker, $0.**

| Metric | V1 |
|---|---|
| Full accuracy (service AND fault) | **79/100 (79%)** |
| Service localization (top-1) | 100/100 |
| Per class — config-and-security | 23/23 (100%) |
| Per class — network | 16/16 (100%) |
| Per class — traffic | 17/17 (100%) |
| Per class — deploy | 10/10 (100%) |
| Per class — **resource-exhaustion** | **8/24 (33%)** |
| Per class — **saturation** | **5/10 (50%)** |

**Reading:** V1 localizes the root *service* perfectly (dependency-walking works),
but its *fault-type* accuracy collapses exactly where the cause is only legible in
logs — OOM/memory/cpu (resource-exhaustion) and conn-pool/slow-query (saturation),
which metrics render as generic "latency/crash". This is the pre-registered
V1-ceiling (H1) shown with numbers, and it is precisely the gap the log-reading
LLM architectures must close to confirm H2. The V2/V3/V4 comparison on this
catalog is the **approval-gated live run** (below) and has **not** been run — no
LLM numbers are fabricated.

> **Phase 11 update — a strong deterministic baseline closes the gap (and a
> caveat).** `V1PlusLogRules` (V1 localization + deterministic log-signature
> classification, no LLM) scores **100/100** on this catalog vs V1's 79. This is
> the H1 gap closed *by a rule engine*. The honest consequence (ADR-0011): because
> the catalog encodes ground truth as deterministic log substrings, a rule engine
> aces it, so **the synthetic catalog cannot by itself prove LLM reasoning adds
> value beyond known signatures**. The LLM archs are expected to tie or lose to
> this baseline here; demonstrating LLM value needs held-out incidents with novel
> wording / contradictory signals (future work). We score broad `(service,
> fault_type)` categories only — not specific DevOps root-cause identification.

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

## Running the 100-case catalog (scale reality)

The DevOps catalog is **offline** (fixtures, no Docker), which removes the live-sim
bottleneck — but the LLM architectures still call Gemini:

- **V1** (deterministic, no LLM) runs all 100 **for free** — the measured baseline
  above (H1 evidence).
- **V2/V3/V4** over 100 cases × repeats is still many hundreds of Gemini calls and
  will trip the free-tier RPM limit. The plan is a **stratified sample** (N per
  group) for the LLM archs in a single **operator-approved** live run, with V1 on
  the full 100. Numbers are not fabricated and not run until approved.
- CI stays on the `mock` provider; catalog construction, fixtures, scoring, and
  router logic are all deterministically testable offline
  (`tests/test_devops_catalog.py`).
