# ADR-0011 — Phase 11: correctness & evaluation hardening

**Status:** Accepted (2026-11-29)
**Context:** a second independent static review raised 13 findings
(`docs/TECHNICAL_AUDIT_P11.md`), all verified against the code. This records the
decisions; every fix shipped with regression tests, strict mypy, Ruff, pytest.

## Decisions

### Correctness (fail-closed, evidence-grounded)
1. **Evidence actually propagates.** V4's reinvestigation now carries the real
   re-collected metric values and bounded, sanitized log *contents* into the RCA
   and critic prompts (`extra_context`), and V3/V4 read logs on the first pass.
   Previously only a log *count* was recorded, so reflection could not change the
   model's inputs.
2. **Structured LLM output is validated and the critic is fail-closed.**
   `structured_call` runs `schema.model_validate`; malformed output becomes an
   empty result. The critic ends the loop / yields VALIDATED only on an explicit,
   well-formed `valid=True` — never by defaulting a missing field to true.
3. **Recovery is measured on fresh deltas.** The verifier captures a pre-remediation
   baseline and requires `(post − baseline) ≥ min_requests` of new traffic with a
   delta error rate within threshold — cumulative counters cannot pass as recovery.
4. **UNVALIDATED is distinct from VALIDATED.** V1–V3 (and malformed-critic V4) are
   `UNVALIDATED`. The planner refuses REJECTED/INCONCLUSIVE and requires
   **deterministic evidence corroboration** (metric signature or known log
   signature) for UNVALIDATED — confidence alone never qualifies.

### Evaluation & architecture
5. **Log analysis in V3/V4** (bounded, untrusted) — the capability the DevOps
   catalog is designed to test.
6. **Raw vs validated accuracy** reported separately.
7. **Multi-cause precision/recall/F1 over (service, fault_type) pairs**, not
   service names alone.
8. **A strong deterministic baseline, `V1PlusLogRules`** (metric graph-walk + log
   signatures, no LLM). *Measured: 100/100 on the DevOps catalog vs V1's 79.*
9. **Router evidence-sufficiency gate** + a confidently-incorrect-V1 metric.
10. **Explicit SQLite resume** (`V4.resume`) tested across a simulated crash.
11. **One shared rate limiter/invoker** across all architectures and cells.
12. **Failure metrics** (completion rate, failed-call latency, partial tokens)
    reported separately from success accuracy.
13. **Generated dashboard data is imported** and consistency-checked.

## The honest headline finding (do not manufacture a LangGraph win)

`V1PlusLogRules` scores **100/100** on the synthetic DevOps catalog because the
catalog encodes each incident's ground truth as a deterministic log substring,
which a rule engine matches exactly. **Therefore the synthetic catalog cannot, by
construction, demonstrate that LLM reasoning adds value beyond known signatures.**
Any live V2/V3/V4 run on it is expected to tie or lose to the rule baseline, and
that is the result we will report. Demonstrating LLM value requires *held-out*
incidents whose signatures are NOT in the rule set (novel/ambiguous wording,
contradictory signals) — explicitly future work, not claimed here.

Consequently we **do not claim specific DevOps root-cause identification** (e.g.
"identified an OOM"): only the broad `(service, fault_type)` classification is
scored; the DevOps category is log flavor + metadata.

## Live benchmark: verified Gemini limits & call budget

Free-tier limits for `gemini-flash-lite` vary by version/project and are not
guaranteed; the conservative, project-configured planning assumption is **15 RPM
/ 250k TPM / 500 RPD** (newer 2.5/3.1 flash-lite report up to 30 RPM / 1M TPM /
1,500 RPD). The authoritative per-key value must be read from Google AI Studio.
**RPD is the binding constraint** for a full sweep.

Per-incident Gemini calls: V1 = 0, V1PlusLogRules = 0, V3 ≈ 2, V4 ≈ 4–6,
V2 ≈ 5–7, routers ≈ V1 + fractional escalation.

| Scope | Est. Gemini calls | Fits 500 RPD? |
|---|---|---|
| Stratified 2/category = 12 incidents, repeats=1 | ~200–260 | yes |
| Stratified 1/category = 6 incidents, repeats=3 | ~300–380 | yes |
| Full 100 catalog, all LLM archs, repeats=1 | ~1,600–2,000 | no (needs tier-1 / multi-day) |

**Recommendation:** stratified 12 incidents, repeats=1 (~230 calls, ~15–20 min at
15 RPM). Deterministic archs (V1, V1PlusLogRules) run the full 100 for free.
**Not executed without explicit operator approval.**

## Alternatives considered
- **Keeping the critic fail-open** — rejected: silently validates on malformed
  output, the opposite of a safety gate.
- **Letting confidence alone justify UNVALIDATED remediation** — rejected
  (operator requirement): deterministic evidence is required.
- **Running the full 100-case LLM sweep now** — rejected: exceeds the free-tier
  RPD and is billable-adjacent without approval; and the catalog can't prove LLM
  value anyway.
