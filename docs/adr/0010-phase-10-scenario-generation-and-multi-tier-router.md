# ADR-0010 — Phase 10: scenario generation & multi-tier router

**Status:** Accepted (2026-11-29)
**Context:** Phase 9 made the benchmark honest (no leakage, typed failures,
per-cell isolation). Phase 10 must make it *deep* enough to answer whether the
multi-agent architecture ever earns its cost — with enough diverse incidents to
be convincing, and without gaming the result. Methodology (pre-registered
hypotheses H1–H4) is in `docs/PHASE_10_EVALUATION.md`.

## Decisions

1. **Generate scenarios; don't hand-author ~100.** `evaluation/generator.py`
   produces a seeded, reproducible sweep over root service × fault type × severity
   × distractor × drive volume. *Why:* 100 hand-written YAMLs would be
   near-duplicates and prone to mislabeling; a generator's ground truth is correct
   **by construction** (we label exactly the fault we inject) and is trivially
   reproducible and diverse. A few hand-authored *signature* incidents remain in
   `simulation/scenarios/held_out/` for human-readable hard cases.

2. **Generate only observably-distinct faults (`latency`/`error`/`crash`).**
   *Why:* the simulator supports `cpu`/`memory`, but its telemetry surfaces them
   identically to `latency` (no CPU/RSS gauge). Labeling them as a distinct
   `fault_type` would be unscoreable. A resource-exhaustion class is **deferred**
   until the sim exposes a distinguishing signal — documented, not faked.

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
  generator is more diverse, reproducible, and auditable.
- **Generating cpu/memory as distinct faults** — rejected: unscoreable with
  current telemetry; would fabricate difficulty.
- **Running all 100 live now** — rejected: hours of wall-clock + RPM limits, and
  billable-adjacent without approval; and it would pre-empt the honesty contract.

## Consequences / how we measure

- The suite scales to 100+ honest, diverse, leak-free incidents with correct
  ground truth; V1 can establish the large-N baseline for free.
- Whether V4 (or `router_multi`) wins is **not** decided by this ADR — it is
  deferred to the approved live run, reported per class, nulls included. The
  benchmark will not be reshaped to force a win.
