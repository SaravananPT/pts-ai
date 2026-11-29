# Phase 12 — Held-out challenge suite & final comparative benchmark plan

**Status:** pre-registered (authored before any live LLM run). 2026-11-29.
**Depends on:** `docs/PHASE_10_EVALUATION.md` (hypotheses H1–H4), `docs/PHASE_11_*`.

This document records, *before* the measurement, why the held-out challenge suite
exists, how it is built, what it predicts, and the exact plan + call budget for
the final live comparative benchmark. Results are filled in only after the gated
run is approved and executed. **No LLM numbers are claimed here.**

## 1. Why a held-out suite

The offline DevOps catalog (`evaluation/devops_catalog.py`, 100 cases) encodes
each fault as a **known log substring**. Measured offline at $0:

| Architecture | DevOps catalog (100 cases) |
|---|---|
| V1 · deterministic (metrics graph-walk) | **79/100** |
| V1+ · log rules (metrics + fixed signatures) | **100/100** |

`V1PlusLogRules` acing the catalog is the honest problem: the ground truth *is* a
substring a rule engine matches, so that suite **cannot** demonstrate an LLM
reasons beyond a fixed signature table (H2). We need incidents whose signal is
**not** a known substring and that require correlation, not lookup.

## 2. What the challenge suite is

`evaluation/challenge_catalog.py` — 13 hand-authored offline cases (reusing the
`DevOpsCase` / `FixtureTelemetry` surface, so V1–V4 run unchanged, no Docker),
across four families. Ground truth is correct by construction; the architecture
still sees only an anonymized id + symptom-only description (no leakage).

| Family | n | What makes it hard |
|---|---|---|
| `novel-signature` | 4 | A CPU/memory fault described with wording **absent** from `tools/signatures.py`, AND whose metrics mislead (looks like latency or a crash). `classify_logs()` returns `None`; only interpreting the unfamiliar text recovers the fault. |
| `conflicting-evidence` | 3 | A loud red herring (highest error rate / tripped breaker / benign client 4xx) competes with the quieter true root; only the dependency direction decides. |
| `incomplete-telemetry` | 3 | The root emits no logs and/or no metrics (dark host / pipeline gap / hole in the middle of the chain); the cause must be inferred from a caller's view. |
| `multi-cause` | 3 | Two **independent, concurrent** root causes (not a cascade); a single-hypothesis answer scores ≤ 0.5 recall. |

### Integrity

The baseline is **not** modified to lose (project rule; Phase-12 review). These
are realistic failure modes; we only measure where the baseline's *known* limits
— no CPU/RSS gauge, a fixed signature list, a single-cause graph walk — naturally
bite. `tests/test_challenge_catalog.py` locks the invariants: every ground-truth
fault is classifiable, and every `novel-signature` root's logs are verified to
**not** match the signature table (so the family genuinely tests reasoning).

## 3. Measured deterministic baseline on the challenge suite ($0, no LLM)

`make bench ARCH=v1 SUITE=challenge` and `ARCH=v1_log_rules`:

| Architecture | Challenge (13) | novel-signature | conflicting | incomplete | multi-cause |
|---|---|---|---|---|---|
| V1 · deterministic | **8/13 (62%)** | 0/4 | 3/3 | 2/3 | 3/3 |
| V1+ · log rules | **8/13 (62%)** | 0/4 | 3/3 | 2/3 | 3/3 |

Both deterministic baselines score the same 62% — and **0/4 on
novel-signature** — vs `V1+`'s 100/100 on the DevOps catalog. Service
localization stays strong (12/13). This is the leak-free gap the LLM
architectures must close to earn their cost (H2). Multi-cause F1 is 0.54: the
baselines name the primary cause but miss the independent secondary one — the
dimension where a parallel multi-agent approach (V4) *could* win (H3).

## 4. Hypotheses this suite tests

- **H2 (LLM value beyond lookup):** an LLM architecture (V2/V3/V4) beats the
  deterministic baselines on `novel-signature` and `conflicting-evidence`. If it
  does **not**, we report that honestly — the deterministic baseline is enough.
- **H3 (multi-agent value):** V4 (parallel specialists + critic) beats V2/V3 on
  `multi-cause` recall/F1. "More agents" must earn its cost or we say so.
- **Abstention quality:** on `incomplete-telemetry`, an architecture that cannot
  determine the cause should abstain (not hallucinate), measured by the
  INCORRECT-vs-ABSTAINED split, not just accuracy.

## 5. Final comparative benchmark plan (GATED — needs approval to run live)

Run every architecture on the **same** incidents; score broad `(service,
fault_type)` pairs only, never a specific DevOps root-cause label.

| Run | Suite | Set | Archs | repeats |
|---|---|---|---|---|
| A | `devops` | stratified subset, `--stratify 2` (12 = 2/class) | all 7 | 1 |
| B | `challenge` | full 13 | all 7 | 1 |

`all 7 = v1, v1_log_rules, v2, v3, v4, router, router_multi`. V1/V1+ are $0 and
already measured; the LLM cost is in V2/V3/V4 + the two routers.

```
make bench ARCH=all SUITE=devops         # add --stratify 2 via the CLI
uv run python -m opspilot_ai.evaluation --architecture all --suite devops --stratify 2
uv run python -m opspilot_ai.evaluation --architecture all --suite challenge
```

### LLM call budget

One LLM "cell" ≈ V2 ~3–8 calls, V3 2 calls, V4 3–6 calls (reinvestigation),
routers escalate a subset. Conservative upper bound ≈ **10 LLM calls per cell per
LLM-architecture**.

- Run A: 12 cases × 5 LLM archs (v2,v3,v4,router,router_multi) × ~10 ≈ **600 calls**.
- Run B: 13 cases × 5 LLM archs × ~10 ≈ **650 calls**.
- **Total ≈ 1 250 calls** worst case; realistically ~700–900.

### Gemini quota (verified 2026-11-29)

- Configured model `gemini-flash-lite-latest` is **live and callable**
  (`generateContent` supported; input 1 048 576 / output 65 536 tokens) —
  confirmed via a non-billable `models.list` metadata GET, **not** an inference
  call. `gemini-flash-latest` and `gemini-pro-latest` are also available.
- Free-tier limits (Google published, conservative): **15 RPM / 250 000 TPM /
  500 RPD**. The **binding** constraint is **500 requests/day**.
- Implication: the full worst-case budget (~1 250) **exceeds 500 RPD** — so the
  live run must be **split across ≥ 3 days**, or scoped (run A one day, run B the
  next), or capped (fewer archs per day). The client-side limiter already paces
  to 15 RPM; RPD is enforced by splitting runs. Each run is ~15–20 min wall-clock.

### Guardrails

- Approval required before any `generateContent` call (CLAUDE.md: billable ops).
- `mock` provider runs the full stack offline for CI; live runs are opt-in.
- Pre-Phase-9 LLM numbers remain marked "pending re-measure" — not deleted, not
  fabricated — until this plan runs.
