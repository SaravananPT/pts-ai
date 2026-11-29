# ADR-0013 — Phase 12 review corrections & held-out challenge suite

**Status:** Accepted (2026-11-29)
**Context:** the independent review of the Phase-12 branch accepted the core
hardening and asked for four targeted corrections before merge, plus an
additional held-out challenge suite. This records those decisions; every fix
shipped with a regression test, strict mypy (`src`, `simulation/src`), Ruff,
pytest (209 passing), and a passing frontend build. No new framework; no refactor.

## Decisions

### 1. V2 evidence is now attributable (correctness)
V2 previously stored each tool result as free-text `source=f"{name}({args})"`
with no `service` and no `data`. The deterministic remediation validator
(`remediation/planner.evidence_corroborates`) attributes by exact structured
provenance (`Evidence.attributed_service` + `data`), so **no V2 evidence could
ever corroborate** — a correct V2 diagnosis was never eligible for an automated
first response. `V2SingleAgent._evidence_from` now emits the same structured
evidence as V1/V3: `source="metrics:<svc>"` / `"logs:<svc>"`, `service=<svc>`,
and the parsed metrics / log messages in `data`. Non-service tools (e.g.
`get_services`) stay unattributed.

### 2. V2 `submit_diagnosis` is validated against its Pydantic schema
The final-answer tool call is now `_DiagnosisArg.model_validate(args)`. A
malformed submission (e.g. confidence outside `[0,1]`) is **not** finalized; the
error is handed back as a `ToolMessage` so the agent resubmits. The loop
finalizes only on a schema-valid diagnosis.

### 3. "Idempotent restart" wording removed
Restart is a **safe, reversible first response**, not a strictly idempotent
operation (it drops in-flight work and resets process state). Reworded in
`remediation/planner.py` (action rollback text), `remediation/executor.py`
(module docstring), `docs/ARCHITECTURE.md`, and the dashboard
(`frontend/src/data.ts`, `frontend/public/static.html`). ADR-0005's historical
hedge is left intact as a decision record.

### 4. Held-out challenge suite (evaluation integrity)
`evaluation/challenge_catalog.py` — 13 offline cases across four families
(`novel-signature`, `conflicting-evidence`, `incomplete-telemetry`,
`multi-cause`), reusing the `DevOpsCase`/`FixtureTelemetry` surface and a new
`--suite challenge`. Pre-registered in `docs/PHASE_12_CHALLENGE_SUITE.md`.

**Why:** `V1PlusLogRules` scores 100/100 on the DevOps catalog because ground
truth there *is* a known log substring; that suite cannot show LLM value beyond
lookup. The challenge suite deliberately targets the baseline's known limits
(no CPU/RSS gauge, fixed signature list, single-cause graph walk) with realistic
incidents. The baseline is **not** modified to lose.

**Measured ($0, no LLM):** both V1 and V1+ drop to **8/13 (62%)**, with **0/4 on
novel-signature** and multi-cause F1 0.54 — the leak-free gap LLM architectures
must close (H2/H3 in `docs/PHASE_10_EVALUATION.md`). No LLM numbers are claimed
until the gated live comparative run is approved.

## Alternatives considered
- *Make `V1PlusLogRules` fail the DevOps catalog* to create headroom — rejected:
  that games the baseline, violating evaluation integrity. The held-out suite
  earns the gap honestly instead.
- *A new scenario DSL / framework for the challenge cases* — rejected: the
  existing `DevOpsCase` fixture surface already serves offline cases; no new
  dependency or refactor is warranted.

## Failure behavior & verification
Regression tests: `tests/test_v2_single_agent.py` (structured evidence →
eligible plan; log-evidence attribution; malformed-diagnosis reject-and-resubmit)
and `tests/test_challenge_catalog.py` (four families present; ground-truth faults
classifiable; novel-signature logs verified to defeat the signature table;
multi-cause has two distinct roots). `make check` green.
