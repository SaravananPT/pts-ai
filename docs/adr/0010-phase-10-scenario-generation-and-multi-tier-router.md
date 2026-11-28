# ADR-0010 — Phase 10: scenario generation & multi-tier router

**Status:** Accepted (2026-11-29)
**Context:** Phase 9 made the benchmark honest (no leakage, typed failures,
per-cell isolation). Phase 10 must make it *deep* enough to answer whether the
multi-agent architecture ever earns its cost — with enough diverse incidents to
be convincing, and without gaming the result. Methodology (pre-registered
hypotheses H1–H4) is in `docs/PHASE_10_EVALUATION.md`.

## Decisions

1. **"100 scenarios" = a realistic DevOps incident catalog, evaluated offline.**
   The user's intent is real DevOps failure modes (OOM, cert-expiry, disk-full,
   DNS, connection-pool exhaustion, bad deploy, dependency outage, rate-limiting,
   …), not permutations of the sim's three fault primitives. The live 3-service
   sim cannot *produce* these and its metrics cannot distinguish them, so the
   catalog is a **fixture dataset** (`evaluation/devops_catalog.py`): per-case
   synthetic metrics **and log lines**, scored **offline** (no Docker). Ground
   truth is correct by construction; the architecture still receives only an
   anonymized symptom (no leakage). *A first attempt used a parameterized
   sim-fault generator — removed as a misread of the requirement.*

2. **The failure signature lives in the logs.** *Why:* this is the point of the
   set — metrics alone are ambiguous (an OOM and a cert error both look like
   errors/crashes), so the catalog measures whether log-reading LLM agents beat
   metrics-only V1 (H2). Expected `fault_type` stays within what the architectures
   classify (latency/error/crash/cpu/memory); the richer DevOps `category` is
   metadata + log flavor. Measured: V1 scores 79/100 — perfect service
   localization but failing on resource-exhaustion (33%) and saturation (50%),
   exactly the log-legible classes.

3. **Keep suites separate (`core` / `held-out` / `generated` / `all`).** *Why:*
   the original core benchmark must stay unchanged and comparable; the large
   generated suite is opt-in via `--suite`.

4. **Report accuracy per incident class.** *Why:* a V4 win on hard classes
   (cascade, competing-hypothesis) averaged against easy classes would be hidden;
   pooled accuracy can refute H2 falsely in either direction.

5. **Multi-tier router is a hypothesis, not an assumed win.** `router_multi`
   (V1→V3→V4 by complexity) is kept only if it beats the 2-tier router on the
   measured mix (H4); otherwise it is documented as rejected (CLAUDE.md: justify
   complexity with evidence).

6. **CI on mock; live measurement gated.** Generation, scoring, router logic, and
   per-class aggregation are all deterministically tested offline. The full-scale
   live run (V1 over all 100 free; a stratified LLM sample) requires explicit
   operator approval — free-tier RPM-limited, billable-adjacent — and has not run.

## Alternatives considered

- **100 hand-written YAMLs** — rejected: duplication + mislabeling risk; a
  templated catalog is more diverse, reproducible, and auditable.
- **Parameterized sim-fault generator** — built first, then removed: it permuted
  latency/error/crash on the sim, which is *not* a realistic DevOps taxonomy.
- **Driving the DevOps catalog through the live sim** — rejected: the sim can't
  produce OOM/cert/DNS/etc., and its metrics can't distinguish them; offline
  fixtures with log signatures are the honest representation.
- **Running the LLM archs over all 100 live now** — rejected: hundreds of Gemini
  calls, RPM-limited and billable-adjacent without approval; pre-empts the
  honesty contract. V1 (free) establishes the baseline; LLMs are a gated run.

## Consequences / how we measure

- The suite scales to 100+ honest, diverse, leak-free incidents with correct
  ground truth; V1 can establish the large-N baseline for free.
- Whether V4 (or `router_multi`) wins is **not** decided by this ADR — it is
  deferred to the approved live run, reported per class, nulls included. The
  benchmark will not be reshaped to force a win.
