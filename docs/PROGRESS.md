# OpsPilot AI — Progress Log

> Read this first at the start of every session.

**Current phase:** hardening after the public launch (2 January 2027)
**Last updated:** 2027-01-02

> Interview-prep: running errors-and-fixes log kept at
> `~/Desktop/OpsPilot-AI-Errors-and-Fixes.md`.

## Architecture note (supersedes original spec)

The project uses an **LLM-provider-independent** design via **LiteLLM**. The
initial provider is **Google Gemini** (`gemini-flash-lite-latest`, free tier).
**No AWS account or Bedrock access is required.** Bedrock remains a configurable
provider for later. See ADR-0001 and ADR-0002.

> Note: `gemini-2.5-flash` returned 404 on the dev project; `gemini-flash-lite-latest`
> is confirmed working. Model id is env-configurable.

## Completed

### January 2027 — independent review, hardening, second held-out suite (2027-01-02)
- **Review:** an independent model (Codex) reviewed the code read-only. Each server-side finding was reproduced with a
  failing test before the fix (`tests/test_remediation_hardening.py`, `tests/test_evidence_gate.py`).
- **Approval:** execution needs two different configured keys; one approval allows one restart; expiry is checked again
  just before the restart; a state change and its audit record commit together.
- **Execution:** a worker that stalls past its lease can no longer restart; telemetry errors no longer leave a proposal
  stuck in `executing`; a failed recovery check is recorded as `unverified`.
- **Recovery check:** restarts are detected from the process start time; every watched service is judged on every pass;
  a failed health check always counts.
- **Gate:** a log line alone cannot blame a service whose metrics are normal. No recorded answer changes.
- **Console:** replay mode without a selected case can no longer send a live request; a proposal shows its own diagnosis.
- **Data:** 150 new held-out cases, committed before any run. V1+ 123/150, V1 109/150.
- **Buyer review (same night):** secrets removed from logs and LLM requests; rules-only answer when the LLM is down;
  restart cooldown, hourly limit and one-at-a-time; a crashed service no longer breaks a live diagnosis; metrics read
  over a window instead of since startup; unreadable services reported as unknown; second failures listed; own service
  map from a file, diagnosis-only by default.
- **Live run on the 150 cases** (commit `6071745`, router_e only, 141 attempts of a 250 cap): 126/150 (125 first attempt,
  one 503 retried) vs V1+ 123/150, p = 0.45; 0/45 wrong on healthy; right service 100/105 vs 99/105.
- **CPU:** the standard process CPU metric is read over the window, so a slow and busy service is named `cpu`, and a healthy
  dependency is no longer blamed when its caller has no CPU left. Recorded cases have no CPU metric, so scores are unchanged.
- **Live test on real processes:** found and fixed digits in timestamps read as error codes, and demo logs that named the
  injected fault (the recorded-case results do not read those logs).
- **100 hard cases** (frozen at `64c6618`, live run at `0f7686a`, 234 attempts of a 450 cap): one LLM call 87, router_e 69
  first attempt (71 after retrying two 503s), V1+ 64. LLM call vs V1+ p = 0.0002; router vs V1+ p = 0.23. Next: route
  unrecognised logs to the LLM, then test on new cases.
- **Router fix** (`a61a539`, `bdeec41`): one LLM call when the suspect service wrote logs the rules do not know; a single LLM
  answer that fits the evidence is accepted before the agent team; healthy systems never cost a call; "crash" is not
  accepted for a service that still answers. An LLM-only fault type stays below the remediation threshold.
- **100 new hard cases** (frozen at `a61a539` before any LLM run, live run at `bdeec41`, 169 attempts): router_e 94 first
  attempt (95 after one 503), one LLM call 87, V1+ 64. Router vs V1+ p < 0.0001; router vs LLM call p = 0.04.
- **100 more hard cases, failures written by OpenAI Codex** (frozen at `d630413`, same router, 169 attempts): first attempt
  router_e 85, one LLM call 75, V1+ 68 (86 and 76 after one retry each). Both new sets together: 179, 162 and 132 of 200;
  router vs V1+ p < 0.0001, router vs LLM call p = 0.0002. All 19 remaining misses are CPU or memory named as latency.
- **Audit of eight review findings** ([`AUDIT_2027_01.md`](AUDIT_2027_01.md)): all confirmed or mostly confirmed, each
  reproduced in `tests/test_audit_findings.py`. Fixed after review, except the prompt wording (finding 3) and the
  agent team question (finding 8). The fixed version has not been scored with the AI yet.
- **Ablation** (does the agent team beat asking the same LLM again?): 54 complex cases frozen at `b2eae98`; run in progress.
- **150-case regression check:** interim version 139 (53 attempts; it exposed the false "crash"), final 142 first attempt,
  144 after two 503s (71 attempts), was 126. Used during development, so not evidence of a gain on unseen cases.
- **Data:** 75 ten-service cases, committed before any run. V1+ 58/75, V1 48/75.
- **Note:** the code changed after the 54-case live run, so its freeze manifest no longer matches and the runner refuses
  to add to that run. Its published results stay as recorded.

### Phase 15-J — live dev batch, cancellation/tracing, API protection + container, crash-safe remediation, operator console, interview walkthroughs (2026-12-14)
- **Live dev batch** (approved ≤300 attempts; 271 used, 8 failed): router_e 48/54 = 88.9% [77.8, 94.8] at 1.09 calls/case;
  v4e 43/54 = 79.6% [67.1, 88.2], first-attempt end-to-end 75.9%, 6/60 runs failed operationally. CIs overlap → no
  superiority claimed. `benchmarks/dev_live/`.
- **A2A:** cancellation (`tasks/cancel`, fresh JWT, `tasks/list` lookup), trace ids, agent-side timing, spans.
  The "5.9 s overhead" was summed parallel round trips incl. inference; measured A2A cost is 75 ms p50.
- **API:** per-identity rate limit (429 + Retry-After), concurrency cap, 413/411; container (`Dockerfile.api`,
  `compose.yml` profile `api`, 262.8 MiB); `/metrics` incl. A2A phases.
- **Remediation:** intent marker + lease + `recover_interrupted`; lost-response replay; duplicate approvals.
  At-most-once dispatch (not exactly-once).
- **Console:** React/TS operator console on the real API (`make console`); Playwright-verified in replay mode.
- **CI:** 4 eval gates, security gate + secret scan, frontend job, API-container job.
- **Docs:** `docs/interview/` (15 walkthroughs, real examples + drift test), ADR-0017, EVALUATION_P15 Components 12–18.
- Tests: 400 passed, 1 skipped.

### Phase 15 (D–I) — live pilot, evaluator v2, router, workflow, MCP, retrieval, observability (2026-12-14)

**362 tests.** Requirement-by-requirement status: `docs/PHASE15_STATUS.md`.
Evaluation record: `docs/EVALUATION_P15.md` (Components 5–11).

- [x] Live pilot (≤113 calls): v4e 10/10, v5e 9/9 on 10 dev cases (n=10, not
      conclusive). It found and fixed an empty-API-key bug in the agents.
- [x] Remediation evaluator v2 and system-level recovery (partial / incorrect).
- [x] Evidence router (`router_e`, `router_e5`): held-out routing accuracy
      74.1% vs 51.9%; 0 false healthy shortcuts.
- [x] Durable remediation workflow + API (roles, idempotency, single execution).
- [x] Real MCP client (216/216 identical diagnoses); shared SQLite jti store.
- [x] Runbook retrieval evaluation (cpu gap fixed); verified-only memory recall.
- [x] Correlation IDs, Prometheus `/metrics`, `/ready`.
- [x] `--resume` bug fixed (completed cells were re-run and re-billed).

**Pending:** full live benchmark (approval); dashboard backend integration; A2A
cancellation and tracing; API rate limiting; API container and compose profiles.

### Phase 15 (A–C) — freeze, evidence gate + splits, V5 container + JWT (2026-12-14)

Branch `phase-15-audit-enhancement` (local commits only, not pushed). Audit:
`docs/TECHNICAL_AUDIT_P15.md`. Evaluation record: `docs/EVALUATION_P15.md`.
ADR-0016. **308 tests** (248 at Phase 14 → 286 after A–B → 308 with auth), ruff,
mypy strict and the `make eval-check` gate. **No live LLM calls.**

- [x] **A: freeze.** The live outcomes are committed after a secrets review
      (`benchmarks/frozen/`, sha256-tested). The published results table is
      recomputed in tests. Golden prompt hashes freeze the V3, V4 and llm_single
      prompts.
- [x] **B1: evidence gate.**
      - Root cause of healthy FPs: the RCA schemas required a service.
      - Added an explicit verdict, ID-tagged evidence, and a deterministic gate.
      - Shared `investigation_core` for V4 and V5, with byte-identical prompts
        (tested).
      - New profiles `v4e`/`v5e`; the historical profiles are unchanged.
- [x] **B2: splits.** Dev and held-out, 54 cases each, with 6 held-out-only
      mechanisms. New metrics: coverage, accuracy-when-answered, abstention
      kinds, grounding, CIs, ECE and Brier. CI gate added.
      - Replay over frozen outputs: V4 healthy FP 4/4 → 0/4; 13 wrong answers
        removed, 0 correct answers lost.
- [x] **C: V5 container.**
      - Root cause: **OOM kill** (exit 137) at 320 MiB, masked by the restart
        policy.
      - Fix: a 512 MiB cap, locked deps, non-root, env allowlist, build once,
        offline mock mode.
      - Soak: 240/240 tasks, peak 301 MiB.
- [x] **C: A2A auth.** Per-call PyJWT tokens (alg, sig, iss, aud, exp, scope,
      replay checks) and Agent Card origin pinning. 22 negative and positive tests.

**Open:**
- live `v4e`/`v5e` accuracy (pilot pending approval);
- the multi-cause "unsafe remediation" scoring limitation;
- the live in-container run.

**Update 2027-01-02:** the live campaign finished (2026-12-22). Held-out and dev
results are in `docs/EVALUATION_INDEX.md` §1, §3 and §10. The dashboard and README
now lead with the held-out split; the public build hides the local-only console.

### Phase 14 — V5 distributed agents over the A2A protocol (2026-12-03)

New architecture demonstrating production agent interoperability (ADR-0015,
`docs/V5_A2A.md`). **248 tests** (+12), mypy strict + Ruff clean. Existing
architectures/tests/results unchanged; V4 untouched.

- [x] **A2A specialists** (`a2a/`) — telemetry + dependency run as independent A2A
      servers (official `a2a-sdk` 1.4, Protocol 1.0, JSONRPC/HTTP, no gRPC); one
      image, role via env; Agent Card discovery, task lifecycle, structured
      artifacts, bearer auth. Reuse V4's exact prompts/schemas.
- [x] **V5 orchestrator** (`architectures/v5_a2a.py`, `v5`) — V4's graph but the
      specialist nodes delegate CONCURRENTLY over A2A; RCA/critic local; checkpoint;
      incident↔thread↔context-id correlation. A comms failure is typed, recorded,
      and forces the diagnosis out of VALIDATED — never a silent success.
- [x] **Reliability** — connect/request timeouts, bounded exponential-backoff
      retry (transport only), typed errors, partial-failure handling, idempotent
      tasks. Remediation safety gate preserved.
- [x] **Benchmark** — `v5` in registry + CLI; additive A2A metrics (overhead,
      remote-failure rate, task completion, retries/timeouts) in Diagnosis/runner/
      report; resumable.
- [x] **Deploy** — `Dockerfile.a2a` + `a2a-compose.yml` (2 agents, 127.0.0.1,
      healthchecks, init, ~600MB) + `make a2a-up/down/smoke`. Sim unchanged.
      Containers build/start/serve cards + accept A2A tasks (cross-container
      protocol confirmed); KNOWN follow-up: uvicorn-PID-1 self-exit under the slim
      image cuts the in-container live-LLM completion (not a protocol defect; the
      real-network integration tests are the authoritative proof).
- [x] **Tests** — unit (mock LLM) + integration (REAL localhost A2A: discovery,
      concurrency, artifacts, auth, invalid/timeout/remote-down, full V5 E2E, and
      "comms failure is never a VALIDATED success"); cross-container `make a2a-smoke`.
- [ ] **Live V5-vs-V4 benchmark on `production`** — GATED (approval + Gemini
      quota). Expected: A2A adds latency/overhead, no accuracy gain (same reasoning
      as V4); value is interoperability + fault isolation. No numbers claimed yet.

### Phase 13 — production catalogue & agentic-value benchmark (2026-12-01)

Answers the central question — *when does agentic AI add value beyond strong
deterministic automation or a single LLM call?* ADR-0014. **236 tests**, mypy
strict + Ruff clean, frontend drift green. No new framework; existing archs/tests
preserved.

- [x] **Behavioural signal model** (`evaluation/failure_model.py`) — telemetry
      derived from a mechanism (distributions, cascade, noise, telemetry gaps,
      varied logs), not pasted keywords. Held-out mechanisms are realistic, NOT
      engineered to dodge signatures.
- [x] **Production catalogue** (`evaluation/production_catalog.py`, 47 cases,
      `--suite production`) — full taxonomy incl. known/unseen/healthy, mechanism
      vs symptom separated. Historical 100-case DevOps suite preserved.
- [x] **Non-agentic single-call baseline** `llm_single` — one structured call, no
      tools/loop; the control for "is an agent necessary?".
- [x] **New metrics** — fault-only accuracy, false-positive rate (healthy),
      abstention rate, evidence correctness (evidence SUPPORTS the prediction),
      remediation eligibility + safety, mean tokens, per-mechanism accuracy.
- [x] **Live-sim behavioural faults** — real bounded-semaphore pool/thread
      exhaustion + real capped-tmpfs disk-fill (labeled approximations, not real
      infra) + healthy baseline scenario. 16 MB tmpfs, no new containers.
- [x] **Resumable live store** (`--resume`, `evaluation/live_store.py`) — persists
      each completed cell so a 500-RPD-limited run resumes without repeating work.
- [x] **Live LLM comparison MEASURED** (`gemini-flash-lite-latest`), complete 47/47
      for v1/v1_log_rules/llm_single/v3/v4; V2 29/47 (hit ~500 RPD, resumes);
      routers pending next window. Full table + honesty notes in
      `docs/PRODUCTION_RESULTS.md`. **Headline: no LLM arch beats deterministic V1+
      (79%) overall; single LLM call ties deterministic (47% unseen); V4 is the
      ONLY arch to beat deterministic on UNSEEN (71% vs 47%) but over-reasons on
      known; every LLM path fabricates root causes on healthy systems (25–100% FP)
      vs 0% deterministic.** Simpler architecture wins overall — reported as-is.

### Phase 12 — third-audit hardening (2026-11-29)

Third independent review of `7ccdcfd`; 9 findings verified in
`docs/TECHNICAL_AUDIT_P12.md`, fixed with regression tests (ADR-0012).
**211 tests**, mypy strict + Ruff clean, frontend build green.

- [x] **Recovery** — `RecoveryVerifier` is counter-reset-aware (a restart zeroes
      counters; post-restart counters are the fresh window) and measures fresh
      latency from the histogram delta; unmeasured latency is `None`, not 0.0.
- [x] **V4** — critic validates against the original bounded metrics + logs (not
      just summarized findings); `_Critique.valid` is `StrictBool` so a non-bool
      is fail-closed UNVALIDATED (malformed), distinct from explicit REJECTED.
- [x] **Attribution** — exact structured `Evidence.service` provenance replaces
      substring matching in remediation corroboration.
- [x] **API** — one shared `LLMInvoker`/rate limiter reused across all requests.
- [x] **Instrumentation** — failed-call wall-clock latency captured; token/cost
      marked unavailable (not zero) when unobservable after an exception.
- [x] **Frontend** — three separate, never-merged benchmark datasets (current
      offline · historical live/superseded · future live/pending).
- [x] **Docs** — remaining idempotency / "V4 most expensive" claims corrected.
- [x] **Stratified subset** — `--stratify N` yields one identical class-balanced
      subset (12 = 2/class) for every architecture.
- [x] **Reproduced offline ($0):** V1 **79/100**, V1PlusLogRules **100/100**

### Phase 12 — review corrections & held-out challenge suite (2026-11-29)

Independent review of the Phase-12 branch accepted the core hardening and asked
for targeted corrections before merge (ADR-0013). **209 tests**, mypy strict +
Ruff clean, frontend build green. No new framework, no refactor.

- [x] **V2 evidence attributable** — `V2SingleAgent._evidence_from` emits
      structured `service` + `data` (`metrics:<svc>`/`logs:<svc>`), matching
      V1/V3, so the deterministic remediation validator can corroborate a V2
      diagnosis (previously impossible: free-text source only).
- [x] **V2 diagnosis validated** — `submit_diagnosis` args are
      `_DiagnosisArg.model_validate`-checked; a malformed submission is handed
      back for resubmission, never finalized.
- [x] **Idempotency wording removed** — restart is a "safe, reversible first
      response," not strictly idempotent (planner, executor, ARCHITECTURE.md,
      dashboard).
- [x] **Held-out challenge suite** — `evaluation/challenge_catalog.py`, 13 cases
      across novel-signature / conflicting-evidence / incomplete-telemetry /
      multi-cause; `make bench SUITE=challenge`; pre-registered in
      `docs/PHASE_12_CHALLENGE_SUITE.md`. Baseline unchanged.
- [x] **Measured ($0):** V1 **8/13**, V1PlusLogRules **8/13** (0/4 on
      novel-signature) — the leak-free gap LLM archs must close (vs V1+'s 100/100
      on the DevOps catalog).
- [x] **Gemini quota verified (non-billable `models.list`):**
      `gemini-flash-lite-latest` live/callable; free tier 15 RPM / 250k TPM /
      **500 RPD (binding)**. Final comparative run plan + call budget documented;
      **GATED** — no live LLM calls run.
      (unchanged). Live stratified LLM run still **gated** (ADR-0011/0012).

### Phase 9 — engineering hardening (2026-11-28)

Driven by an independent static review; all 17 findings verified first in
`docs/TECHNICAL_AUDIT.md`, then fixed with a regression test each. See ADR-0009.
Suite **162 passed**, mypy strict + Ruff clean across four waves.

- [x] **P0 safety core** — recovery verifier requires positive evidence
      (reachable + health + fresh traffic, bounded window); `DiagnosisStatus` so a
      critic-rejected V4 hypothesis can't drive remediation; deterministic,
      abstaining planner (confidence + evidence + supported-fault); approvals
      bound to immutable `action_id` + incident + approver + expiry.
- [x] **P1 reliability** — single `LLMInvoker` (transient-only retry, shared rate
      limit, timeout) for V2/V3/V4; per-model V4 cost accounting;
      evidence-driven critic reinvestigation; durable SQLite checkpointing +
      resume test.
- [x] **P1 eval integrity** — anonymized, symptom-only incidents (no answer
      leakage); typed outcome statuses (infra/provider/abstain/incorrect/correct)
      with accuracy over attempted only; unique per-cell execution ids;
      multi-root-cause scoring; sim ports bound to localhost + CPU caps.
- [x] **P2** — corrected doc overclaims (durability, idempotency, "V4 most
      expensive", estimated cost); frontend benchmark data generated from
      `report.json` (`make frontend-data`).
### Phase 11 — correctness & evaluation hardening (2026-11-29)

Second independent review; 13 findings verified in `docs/TECHNICAL_AUDIT_P11.md`,
fixed with regression tests (ADR-0011). 190 tests, mypy strict + Ruff clean.

- [x] **P0 correctness** — evidence contents propagate into V4 RCA/critic prompts;
      strict Pydantic validation + fail-closed critic; fresh-delta recovery
      verification; `DiagnosisStatus.UNVALIDATED` with a deterministic
      evidence-corroboration gate (confidence alone never qualifies).
- [x] **P1 eval/arch** — log analysis in V3/V4; `V1PlusLogRules` deterministic
      baseline; (service,fault) precision/recall/F1; raw vs validated accuracy;
      router evidence-sufficiency + confidently-incorrect-V1; SQLite resume;
      shared rate limiter; failure metrics; generated dashboard data imported.
- [x] **Measured offline ($0):** V1 79/100, **V1PlusLogRules 100/100** on the
      DevOps catalog. Honest consequence: the synthetic catalog cannot prove LLM
      value beyond known log signatures (a rule engine aces it).
- [ ] **Live stratified LLM benchmark (gated)** — 6 categories × V1, v1_log_rules,
      V2, V3, V4, both routers; ~200–260 Gemini calls (ADR-0011). Not run.

### Phase 10 — evaluation depth (2026-11-29)

Mock-first; pre-registered methodology in `docs/PHASE_10_EVALUATION.md` (ADR to
follow). Live accuracy measurement gated on operator approval (not run).

- [x] **Multi-tier router (P2-14)** `router_multi`: V1 probe → V3 on simple, V4
      only on complex (complexity scored from the free V1 probe). A hypothesis
      (H4), kept only if it beats the 2-tier router — not assumed.
- [x] **DevOps incident catalog (P2-15)** `evaluation/devops_catalog.py`: 20 real
      failure-mode templates (OOM, cert-expiry, disk-full, DNS, conn-pool, bad
      deploy, rate-limit, …) → 100 offline fixture cases with synthetic metrics +
      **log signatures**, scored offline (no Docker), reproducible, leak-free,
      ground truth by construction. `make bench ARCH=<id> SUITE=devops`.
- [x] **Measured V1 baseline (real, $0):** 79/100 — 100% service localization but
      33% on resource-exhaustion and 50% on saturation (signal is in logs, not
      metrics). This is the H1 ceiling the LLM archs must beat to confirm H2.
- [x] **Per-class reporting** — accuracy broken out by incident class/group.
- [x] 2 signature held-out sim scenarios; DevOps-catalog + router + report tests.
- [ ] **Live LLM measurement (gated)** — V2/V3/V4/routers over a stratified
      catalog sample in one approved Gemini run; then regenerate report + frontend.
- [ ] (removed) parameterized sim-fault generator — a misread of "100 scenarios".

### Phase 1
- [x] Inspected Mac environment (arm64, macOS 26.5, 8 GB RAM, ~21 GB free).
- [x] Confirmed toolchain: git, brew, uv 0.12, Python 3.12.0, node 22.
      (aws CLI & docker absent — aws not needed; docker deferred to Phase 2.)
- [x] Git repo initialized (`main` branch).
- [x] uv project with Python 3.12; `pyproject.toml` with Ruff, mypy (strict),
      pytest, coverage.
- [x] `.gitignore`, `.env.example`, `LICENSE` (MIT), `Makefile`.
- [x] Docs: `README.md`, `CLAUDE.md`, `PROJECT_PLAN.md`, this file,
      `ARCHITECTURE.md`, `EVALUATION.md`, ADR-0001, ADR-0002.
- [x] Typed settings (`config/settings.py`) — env-driven, nested LLM config,
      `SecretStr` for keys.
- [x] Structured logging (`logging.py`, structlog).
- [x] Provider-independent LLM layer (`llm/`): provider registry, abstract
      `LLMClient`, LiteLLM client (timeout, retries w/ backoff, rate limiter,
      token + cost tracking), mock client, factory.
- [x] Provider-neutral schemas (`schemas/llm.py`).
- [x] Mocked unit tests for all of the above.

- [x] `make check` green: Ruff + mypy (strict) + **41 passed**, 1 skipped, 96% cov.
- [x] Live Gemini smoke test (operator-approved, `--run-live` gated). Verified
      end-to-end: `gemini-flash-lite-latest` → `gemini-3.5-flash-lite`, returned
      `'Pong'`, 21 tokens, ~$0.000008. Key stored in gitignored `.env` only.

- [x] First git commit — `8fcc356` (Phase 1).

### Phase 2 (core complete)
- [x] Docker runtime: **Colima** (2 CPU / 3 GB / 20 GB), not Docker Desktop
      (8 GB budget). Fixed stale `credsStore: "desktop"` in `~/.docker/config.json`.
- [x] Simulation package `opspilot_sim` (uv workspace member): one image, three
      roles set by env (`api-gateway → order-service → payment-service`).
- [x] Health checks (`/health`, `/ready`), structured **JSON logs** (trace-id
      propagated across the chain), Prometheus **`/metrics`**.
- [x] Runtime **fault injection** (`/_control/fault`): latency, error, cpu,
      memory, crash.
- [x] Docker Compose (3 services, 256 MB cap each) + Makefile `sim-*` targets.
- [x] 2 labeled scenarios (`payment-latency-cascade`, `order-error-spike`) +
      driver `run_scenario.py`; RAM/CPU monitor (`make sim-mem`).
- [x] Verified end-to-end: smoke 5/5×200; latency 10/10×502 @ ~3.4s (cascade);
      error 10/10×502 (payment healthy = distractor). ~140 MB total RAM.
- [x] 16 new sim tests (TestClient, no Docker); full suite **58 passed**.

### Phase 3a (done — V1 baseline)
- [x] Incident/diagnosis schemas (`schemas/incident.py`) — shared contract for V1–V4.
- [x] Investigation tools: `TelemetryTool` (health/metrics/logs over HTTP; parses
      Prometheus, **excludes the `sim_active_faults` answer-key gauge**),
      `Topology` dependency graph. Added `/_debug/logs` ring-buffer to the sim.
- [x] **V1 deterministic** RCA: graph walk from entry, follows dependency-failure
      *outcomes* (timeout→latency, 5xx→error) to the root. No LLM.
- [x] Benchmark harness + runner + CLI (`python -m opspilot_ai.evaluation`).
- [x] **V1 baseline measured: 2/2 (100%), ~67 ms, $0.00** (see EVALUATION.md).
- [x] 16 new tests; full suite **74 passed**. Fixed the latency-cascade "None"
      bug (upstream timeout cancels the slow call → classify from the outcome).

### Phase 3b (done — V2 single LangChain agent)
- [x] `langchain-core` + `langchain-litellm` added; `ChatLiteLLM` built from our
      provider-independent settings (`architectures/langchain_model.py`).
- [x] `V2SingleAgent`: bounded tool-calling loop; tools wrap `TelemetryTool`;
      finishes via a `submit_diagnosis` final-tool. Injectable chat model →
      fully offline-testable (scripted fake). Tracks llm_calls/tool_calls/tokens/cost.
- [x] Wired into benchmark CLI (`--architecture v2`); 5 offline tests.
- [x] **V2 live result: 2/2 (100%), ~6.7 s, ~$0.0028/incident.** vs V1 (67 ms, $0):
      same accuracy, ~100× slower, real cost → see EVALUATION.md.
- [x] Full suite **78 passed**; ruff + mypy clean.

### Phase 4a (done — V3 sequential + adaptive router)
- [x] Hard scenario `payment-slow-degradation` (soft latency under timeout; no
      failure trail) — makes V1 break (blames api-gateway).
- [x] `V3Sequential`: deterministic evidence → telemetry-analyst LLM →
      root-cause-analyst LLM (structured output via a bound tool per step).
- [x] `AdaptiveRouter`: run V1; if confident (>=0.7, not "unknown") keep it, else
      escalate to V2; folds the cheap probe's cost into the result.
- [x] Shared `estimate_cost` helper; wired `v3` + `router` into benchmark CLI.
- [x] 9 new offline tests (scripted fake models / fake architectures); **83 passed**.
- [x] **Measured (3 scenarios):** V1 67% / 66ms / $0; V2 100% / 3462ms / $0.0051;
      V3 100% / 2375ms / $0.0025; **router 100% / 1225ms / $0.0016**. See EVALUATION.

### Phase 4b (done — V4 LangGraph)
- [x] `langgraph` added; `V4LangGraph`: `StateGraph` with supervisor →
      **parallel** telemetry + dependency agents (reducer fan-in) → root_cause →
      **critic** with bounded re-investigation loop (`operator.add` reducers).
- [x] `structured_call` helper shared across V3/V4; `v4` + `router4` in CLI.
- [x] 3 offline tests incl. the critic rejection→re-investigation loop; **86 passed**.
- [x] **Measured (3 scenarios):** V4 100% / 3861 ms / $0.0047 — the *slowest*
      (not the most expensive: V2's autonomous tool loop cost $0.0051 > V4), no
      accuracy gain vs V2/V3 here → "more agents ≠ better" (see EVALUATION).

**Phase 4 complete: all four architectures (V1–V4) + adaptive router implemented
and benchmarked live. Router wins cost/accuracy; V4 needs harder scenarios.**

### Phase 5a (done — safe autonomous resolution loop)
- [x] `schemas/remediation.py`: action / authorization / approval / verification /
      audit / ResolutionReport contracts.
- [x] `guardrails/authorization.py`: **deterministic allow-list** authorizer —
      the LLM proposes, it never authorizes (anti-injection enforcement point).
- [x] `remediation/`: deterministic planner (fault→restart), least-privilege
      `DockerRestartExecutor`, `ResolutionPipeline` (any stage can veto; audited),
      `ApprovalPolicy` (AutoApprove / interactive HITL prompt).
- [x] `verification/`: `RecoveryVerifier` confirms recovery from fresh telemetry.
- [x] ADR-0005 (deterministic authz + HITL). Makefile `resolve` / `bench` targets.
- [x] 17 new tests (every veto path); full suite **100 passed**.
- [x] **Live demo verified:** payment-latency-cascade → diagnose→authorize→approve
      →restart payment→verify → **RESOLVED**. (restart clears the in-memory fault.)

### Phase 6a (done — FastAPI backend)
- [x] `architectures/registry.py`: single `build_architecture(name, …)` used by
      both the benchmark CLI and the API (CLI refactored to use it).
- [x] `api/app.py`: `create_app` factory with `GET /health`, `GET /scenarios`,
      `POST /diagnose` (runs any architecture against live telemetry); API-key
      auth (`X-API-Key`, disabled if unset); request/audit logging middleware.
      Execution is deliberately NOT exposed (stays behind the approval pipeline).
- [x] Injectable architecture builder → API tested offline (stub arch, no sim/LLM).
- [x] `OPSPILOT_API_KEY` setting; Makefile `api` target; `python -m opspilot_ai.api`.
- [x] 7 API tests; full suite **111 passed**. **Live-verified** with curl:
      /health, /scenarios, /diagnose(v1) → real Diagnosis JSON.

### Phase 6b / 7 / 8 (done)
- [x] **CI** (`.github/workflows/ci.yml`): ruff + format-check + mypy + pytest,
      fully offline. Verified locally.
- [x] **Benchmark rigor:** `--repeats N` for nondeterminism; `--architecture all`
      runs every architecture and writes `benchmarks/report.json`; `report.py`
      aggregation (accuracy, mean±stdev latency, per-scenario success) + markdown.
      Runner **hardened** to tolerate per-cell LLM errors (record miss, continue).
- [x] **Interview deliverables** (kept OUTSIDE the repo, in a personal prep
      folder — not pushed): senior Q&A + résumé bullets + errors/fixes log.
      README results table stays in-repo.
- [x] 3 report tests; full suite **114 passed**; ruff + mypy clean.

### Phase 5b — persistent incident memory (done)
- [x] `memory/store.py`: SQLite-backed `IncidentMemory` (record / recent /
      find_similar by service+fault); stdlib only, no extra service (ADR-0006).
- [x] Wired into `ResolutionPipeline` (optional `memory=`): records every report;
      surfaces a `recall` audit step for similar past incidents during diagnosis.
- [x] Live-verified: running a scenario twice → 2nd run shows
      "1 similar past incident; last resolved=True via restart …".
- [x] 4 memory tests; full suite **118 passed**; ruff + mypy clean.

### Phase 8 — React dashboard (done)
- [x] **React + TypeScript + Tailwind (Vite)** app in `frontend/`: verdict hero,
      benchmark table w/ inline bars, architecture cards, resolution stepper,
      labeled scenarios, topology, findings — all real data, theme-aware.
- [x] Builds clean (`tsc -b && vite build`), **verified rendering via Playwright**
      (0 console errors). No-build static version at `frontend/public/static.html`.
- [x] Also published as a shareable Artifact; branded PTS AI / OpsPilot.

### Observability — Langfuse (done)
- [x] `observability.py`: opt-in Langfuse tracing via LiteLLM's callback — one
      registration traces every LLM call (V2/V3/V4) with no per-call code.
      Wired into API + benchmark + resolution entrypoints; keys are `SecretStr`,
      env-driven, never logged. ADR-0007; 4 tests; full suite 130 passed.
      Activate: add `OPSPILOT_LANGFUSE_*` keys from cloud.langfuse.com to `.env`.

### Bucket B enhancements (done)
- [x] **Runbook retrieval** (Knowledge agent): `knowledge/runbooks.py` — keyword-
      scored library; the resolution pipeline surfaces the relevant runbook as a
      `runbook` audit step. (Seam to upgrade to vector/pgvector later.)
- [x] **Cost-aware model routing**: `OPSPILOT_LLM__MODEL_FAST/STRONG`; V4 uses the
      cheap model for the parallel specialist summaries and the strong model for
      root-cause + critic (falls back to one model when unset).
- [x] **LangGraph checkpointing**: V4 accepts a checkpointer. The benchmark/API
      path uses `InMemorySaver` (process-local, **not** durable). A genuinely
      durable, resumable graph uses the SQLite saver (`checkpointing.py`,
      Phase 9 P1-6), keyed by a **unique per-execution** thread_id (P1-11) so
      repeated trials never resume a prior cell's state.
- [x] 9 new tests; full suite **138 passed**; ruff + mypy clean.

### MCP tool server (done)
- [x] `mcp_server.py` (MCP SDK 2.x `MCPServer`, stdio): exposes `list_services`,
      `get_service_metrics`, `get_service_health`, `get_service_logs`,
      `get_runbook` — reuses the agents' own tools. **Zero LLM cost**, no running
      service. `make mcp`; ADR-0008; 3 tests; full suite **141 passed**.

## Pending (optional — deliberately not built)

- [ ] Semantic incident memory (embeddings + pgvector) — needs billable embed
      calls; SQLite exact-match recall is the deliberate zero-cost choice (ADR-0006).
- [ ] Heavy-infra items (OTel/Grafana/Loki self-host, k8s, Neo4j) — skipped by
      design on the 8 GB budget; cloud Langfuse covers LLM observability.
- [ ] `POST /resolve` over HTTP (two-step HITL); containerize the API.
- [ ] Phase 7+: harder multi-fault / ambiguous scenarios (so V4 earns its cost);
      Next.js dashboard (Phase 8).
- [ ] Phase 6: FastAPI backend, authz, audit logging, guardrails, CI/CD.
- [ ] Phase 7: harder/multi-fault scenarios (so V4 earns its cost); repeat runs
      for nondeterminism variance; optimize tokens/latency; charts.
- [ ] Phase 8: dashboard, architecture diagrams, resume bullets, interview Q&A.
- [ ] Deferred from Phase 2: full OpenTelemetry spans.

## Known notes

- Gemini 3+ emits a deprecation warning for `temperature`/`top_p`/`top_k`
  (still functional); revisit sampling-param handling when it matters.

## Blockers

- None.

## Next steps

1. Operator reviews Phase 2 (simulation).
2. On approval, begin **Phase 3 — Baseline implementations**: investigation
   tools that read the sim's logs/metrics, then V1 (deterministic Python) and
   V2 (single LangChain agent) incident handling, with structured incident
   schemas and baseline accuracy/latency/cost.

## How to run the simulation

```
make sim-up        # build + start the 3 services
make sim-smoke     # healthy checkout through the chain
make sim-scenario SCENARIO=payment-latency-cascade
make sim-mem       # memory per container
make sim-down      # stop
colima stop        # free the VM's RAM when done for the day
```
