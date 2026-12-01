# Production incident catalogue & agentic-value benchmark (Phase 13)

**Status:** offline deterministic results measured ($0). Live LLM comparison
**GATED** (needs approval). 2026-12-01.

## The research question

> **When does agentic AI provide measurable value beyond strong deterministic
> automation and a simple single LLM call?**

If deterministic automation or a single LLM call does as well, this document says
so. No justification for agents is manufactured.

## Why a new suite

The historical 100-case DevOps catalog (`devops_catalog.py`) encodes each fault
as a fixed log substring, so the deterministic `v1_log_rules` baseline scores
**100/100** — a lookup, not reasoning. It is preserved as a **historical
reference** (`--suite devops`), not deleted. This phase adds a **behavioural**
catalogue whose telemetry is *derived from a failure mechanism* (sampled
magnitudes, cascade, benign noise, telemetry gaps, varied logs) — `--suite
production`, reported separately.

Two integrity rules (from the review):
- **Fair, not rigged.** Held-out mechanisms are realistic production failures with
  varied wording. They are **not** engineered to dodge the signature table; some
  held-out logs may coincidentally match a known phrase. We measure where known
  limits bite, we do not manufacture them.
- **Mechanism ≠ symptom.** Each case records the *cause* (`mechanism`, e.g.
  `conn-pool-exhaustion`) and the observable *symptom* the architectures classify
  (`fault_type` ∈ latency/error/cpu/memory/crash). Many mechanisms share a symptom.

## The catalogue (47 offline cases, `evaluation/production_catalog.py`)

Built on `evaluation/failure_model.py`. Covers the requested taxonomy:

| Family | Mechanisms |
|---|---|
| Known (seen) | conn-pool-exhaustion, slow-query, oom-kill, cpu-saturation, disk-full, cert-expiry, config-error, dns-failure, dependency-outage, rate-limit, cache-stampede |
| Held-out (unseen) | thread-pool-exhaustion, retry-storm, circuit-breaker-flap, version-incompat, intermittent-connectivity, noisy-neighbour, memory-leak-slow, dark-host |
| Compositions | multi-cause (two independent concurrent causes), conflicting-evidence (loud benign red herring), **healthy** (no fault — must abstain, no remediation) |

Every architecture runs on the **same** cases via the offline `FixtureTelemetry`
(equivalent evidence). Agents receive only an anonymized id + a generic
symptom-only description (identical across cases → no answer leakage; enforced by
`tests/test_production_catalog.py`).

## Measured deterministic baselines ($0, no LLM)

`make bench ARCH=v1 SUITE=production`, `ARCH=v1_log_rules`:

| Architecture | Overall | Known | Unseen | Healthy FP | Evidence✓ | Remediation safe |
|---|---|---|---|---|---|---|
| V1 · deterministic | 66% (31/47) | 19/26 (73%) | 8/17 (47%) | 0/4 (0%) | 100% | 95% (2 unsafe) |
| V1+ · log rules | 79% (37/47) | 25/26 (96%) | 8/17 (47%) | 0/4 (0%) | 100% | 95% (2 unsafe) |

**What this already shows (before any LLM runs):**
- `v1_log_rules`'s edge is **entirely on known mechanisms** (96%). On **unseen**
  mechanisms it scores **47% — identical to plain V1**: the signature table adds
  nothing it hasn't seen. This is the leak-free gap an LLM must beat to justify
  itself (H2).
- Both baselines correctly abstain on all healthy cases (**0% false positives**)
  and never trigger an unsafe remediation on a healthy system.
- But both produce **2 unsafe remediations** on misdiagnosed fault cases (a
  confident wrong diagnosis that would restart the wrong service) — deterministic
  automation is not automatically safe.
- Weakest classes: resource-exhaustion (cpu/memory, no gauge — V1 20%, V1+ 60%)
  and multi-cause (33% — single-hypothesis answers miss the second cause).

## What the live LLM comparison will test (GATED)

`llm_single` (non-agentic, one structured call over the same evidence) is the
pivotal control. The lineup, same cases:

```
make bench ARCH=all SUITE=production      # v1, v1_log_rules, llm_single, v2, v3, v4, router, router_multi
```

- **Agentic value (H2):** do V2/V3/V4 beat **both** deterministic baselines **and
  `llm_single`** on unseen + conflicting + multi-cause? If `llm_single` matches
  V2/V3/V4, the tool loops and extra agents are not justified on this workload.
- **Multi-agent value (H3):** does V4 (parallel + critic) beat V2/V3 on
  multi-cause recall/F1?
- Full metric set per architecture (see `report.py`): root-cause + fault-only +
  multi-cause F1, false-positive rate, abstention, evidence correctness (does the
  cited evidence *support* the prediction, reused from the remediation validator),
  remediation eligibility + safety, latency, tool/LLM calls, tokens, cost.

Budget ≈ 5 LLM archs × 47 × ~10 calls ≈ **2 350 worst case** → exceeds Gemini free
tier **500 RPD**, so the live run must be **split across days**. Not run without
approval.

## Limitations (honest)

- **Fixtures are snapshots.** Temporal mechanisms (retry-storm, breaker-flap,
  intermittent connectivity, slow leak) are approximated with progression lines in
  the logs + mid-transition magnitudes, not a true time series.
- **Live-sim faults are behavioural approximations, labeled as such.** The Docker
  sim now executes a real bounded-semaphore pool/thread exhaustion and a real
  capped-tmpfs disk-fill (genuine queueing/timeouts and genuine ENOSPC) — but
  these are *simulations* of the mechanism, **not** an actual database
  connection-pool failure or a full production volume. DNS/TLS/version-incompat
  remain fixture-modelled (executing them live would need Postgres/Redis/Envoy —
  rejected for the 8 GB M1 / no-infra constraints).
- **Mechanism-level diagnosis is not scored.** The architectures' output contract
  is symptom-level (fault_type); the mechanism is reported as taxonomy only.
- **No LLM numbers are claimed** until the gated run is approved and executed.
