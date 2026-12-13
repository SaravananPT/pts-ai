# Phase 15 — Comprehensive Engineering Audit & Enhancement Plan

**Status:** audit complete, plan proposed, **no implementation yet** (awaiting approval).
**Branch:** `phase-15-audit-enhancement` (from `main` @ 5d25279). Audited 2026-12-13.

**Baseline verified (actual commands, this session):**

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run mypy src simulation/src` | Success, 77 source files |
| `uv run pytest -q` | **248 passed, 1 skipped** (live smoke), 1 deprecation warning (a2a legacy tracing) |
| live store `benchmarks/production_live/outcomes.jsonl` | v1/v1+/llm_single/v3/v4 = 47 each, v2 = 29, routers = 0, v5 = 0 |

Legend: **[V]** verified in code during this audit · **[H]** hypothesis, needs reproduction.

---

## 1. Current status of every architecture and component

| Component | Status | Verified evidence |
|---|---|---|
| V1 deterministic | Implemented, tested, measured live (66%) | `architectures/v1_deterministic.py` |
| V1+ log rules | Implemented, measured (79%) | `architectures/v1b_log_rules.py:41` uses `tools/signatures.classify_logs` |
| llm_single | Implemented, measured (68%, healthy FP 25%) | the only LLM schema that allows abstention (`llm_single_call.py:41`) |
| V2 single agent | Implemented, **partial live run (29/47)**, not comparable | `v2_single_agent.py` |
| V3 sequential | Implemented, measured (53%, healthy FP 100%) | strictly dominated |
| V4 LangGraph | Implemented, measured (68%, unseen 71%, healthy FP 100%) | `v4_langgraph.py` |
| V5 A2A | Implemented; 12 real-TCP integration tests pass; **container live path broken; no live benchmark** | `architectures/v5_a2a.py`, `a2a/` |
| router / router4 / router_multi | Implemented, offline-tested, **no live numbers** | `routing/router.py` |
| Remediation pipeline | Implemented (CLI only), in-memory approvals | `remediation/pipeline.py` |
| MCP | **Server only; no agent consumes it** (no `ClientSession` anywhere in `src/`) | `mcp_server.py` |
| Incident memory | SQLite exact-match; only used for an audit note | `memory/store.py:77` |
| Runbooks | Keyword lookup; only used for an audit note | `knowledge/runbooks.py` |
| Checkpointing | InMemory in benchmark/API; SQLite resume implemented and tested for V4 only | `architectures/checkpointing.py` |
| API | `/health /scenarios /diagnose /resolve(dry-run) /incidents`, API-key auth | `api/app.py` |
| Observability | Langfuse via LiteLLM OTel callback; structlog; prometheus-client in sim + telemetry tool | `observability.py` |
| CI | ruff + format + mypy + pytest. No frontend build, docker build or dep scan | `.github/workflows/ci.yml` |
| Frontend | React dashboard with historical/current/pending sets labeled | `frontend/src/data.ts` |

---

## 2. Confirmed gaps (prioritized), with root cause, fix, alternatives, effort, acceptance

### P0 — Critical

**G1. Healthy-system false positives (V2/V3/V4 = structural, V5 inherits)** [V]
- *Where:* `v4_langgraph.py:56-61` (`_RootCause.root_cause_service: str`, required, no default), `v3_sequential.py:36`, `v2_single_agent.py:71`; RCA prompt `v4_langgraph.py:108` ("Correlate … into a single root-cause service"); the critic schema has no "no incident" verdict.
- *Root cause:* the output contract **cannot express "healthy"**. Only `llm_single` has an abstain path (empty default + prompt), and it is the only LLM arch below 100% FP. The 100% is a schema/prompt artefact, not a reasoning finding.
- *Secondary:* `confidence` defaults to **0.7** in every LLM schema (`v4:59`, `v3:38`, `v2:73`, `llm_single:45`). That passes both the planner gate (0.6) and the router threshold (0.7) when the model omits it.
- *Sample-size caveat:* healthy n=4. "100%" is 4/4, with a wide CI.
- *Fix:* an explicit `verdict ∈ {incident, healthy, insufficient_evidence}` in all LLM schemas, plus a **deterministic health precheck** (all services reachable, every metric under thresholds, no signature) that the LLM output can't override toward "incident" without cited, attributable evidence. Remove the 0.7 default: a missing confidence becomes `None`, which counts as ineligible.
- *Alternatives:* threshold-only suppression. **Rejected**: the brief forbids it, and it hides unseen failures. LLM-only abstention prompt: weaker, because it isn't verifiable.
- *Acceptance:* the healthy FP rate is measured on an **expanded, independent healthy set (≥20 cases, held out)**. Unseen-mechanism recall is reported alongside, so a drop shows up. V4 and V5 get identical changes. Historical v4 numbers are kept as `v4@historical`.
- *Effort:* M (1–2 days). *Interview value:* very high ("I found the FP was a contract bug, not a model bug").

**G2. Evaluation circularity: one signature table is planner, router gate, V1+, and the evidence-correctness metric** [V]
- *Where:* `tools/signatures.py` is used by `v1b_log_rules.py:41`, `remediation/planner.py:124`, `routing/router.py:58,133`, **and** `evaluation/runner.py:214` (`evidence_correct`).
- *Effect:* V1+'s "100% evidence-correct" holds by construction, and LLM evidence correctness is scored against V1+'s own rules. The remediation gate can **never** corroborate an unseen mechanism that has no signature, so V4's only measured edge can't be actioned (arguably correct, but undisclosed).
- *Fix:* separate **scoring** from **runtime gating**. Evidence correctness is scored against **ground-truth evidence provenance** emitted by `failure_model.py` (which signals the mechanism actually produced), not against `signatures.py`. Keep the runtime gate as is, and document the gate-coverage limit.
- *Acceptance:* the new metric is computed from catalog ground truth, and a test shows V1+ can now score < 100% on evidence if it cites a distractor. Historical metric kept under its old name.
- *Effort:* M.

**G3. V5 container self-exit** [H for root cause, V for symptoms]
- *Facts:* `Dockerfile.a2a:11` runs `pip install .`, which **ignores `uv.lock`**, so the container gets different dependency versions than the tested host env. The container also runs as **root**. `a2a-compose.yml:14` already sets `restart: unless-stopped`, a blind restart policy that masks the exit. `env_file: [.env]` (`:20`) injects the **whole** `.env`, including Langfuse keys, into the specialists.
- *Ranked hypotheses:*
  1. A process receives SIGTERM/SIGINT. A clean exit 0 with no traceback is uvicorn's signal-shutdown signature, and the ~10 s cycle matches the healthcheck interval.
  2. Version drift from the unlocked install (uvicorn/starlette/a2a-sdk).
  3. A lifespan or env interaction from the inherited `.env`.
- *Diagnostic plan (no LLM calls):*
  - Remove `restart`, run one container in the foreground, and read the uvicorn shutdown log line (signal vs lifespan).
  - Run `docker events --filter container=…` and `docker inspect .State` (ExitCode, OOMKilled, FinishedAt).
  - Disable the healthcheck as an A/B.
  - Build from `uv export --frozen` and A/B against the current image.
  - Add a `faulthandler`/signal-logging shim in `a2a/__main__.py` that logs which signal arrived and its sender.
- *Fix (after root cause):* locked install via `uv sync --frozen --no-dev`; non-root user; explicit env allowlist instead of `env_file`; `restart: "no"` in dev (or `on-failure:3` with a documented reason); graceful-shutdown timeout.
- *Acceptance:* both containers stay healthy **≥30 min**. 100 sequential + 20 concurrent mocked-LLM A2A tasks complete with 0 transport failures (needs an `OPSPILOT_LLM__PROVIDER=mock` path in the container). `docker events` shows no die/restart. The root cause is documented with log evidence.
- *Effort:* M (unknown until reproduced). *Interview value:* high (real debugging story).

**G4. Remediation safety gaps** [V]
- **No durable approval / idempotency / replay guard.** `ApprovalDecision` lives in memory, and nothing records "action_id X executed for incident Y". Re-running `resolve` with the same incident and a valid approval executes again.
- **No pre-execution state check.** Between approval and `executor.execute` (`pipeline.py:157`) nothing re-validates that the target is still unhealthy or that the diagnosis still holds (TOCTOU).
- **The blocking `subprocess.run` inside an async pipeline** stalls the event loop for the length of the docker restart.
- **Log-injection path to eligibility.** `evidence_corroborates` substring-matches log lines (`planner.py:124`). An attacker-controlled log line containing `connection refused` can make a crash hypothesis "corroborated". Human approval still gates execution, but the "deterministic evidence" claim is weaker than documented.
- **Memory stores unverified diagnoses** (`store.py:48` records every report), and `find_similar` doesn't filter by `resolved`/validated, so an unsupported diagnosis becomes "precedent".
- *Fix:*
  - Two-stage API: `POST /v1/remediations` (propose → persisted `PENDING`) and `POST /v1/remediations/{id}/approve`, with an approver role and an HMAC-signed grant (`action_id`, `incident_id`, `nonce`, `exp`).
  - SQLite state machine `PROPOSED→APPROVED→EXECUTING→EXECUTED→VERIFIED|FAILED`, with a `UNIQUE(action_id, incident_id)` row and a consumed-nonce table.
  - Re-check telemetry before execution.
  - `asyncio.to_thread` for the executor.
  - A restart-during-remediation test (EXECUTING found on startup → mark `NEEDS_RECONCILE`, never auto-re-execute).
  - Memory stores the validation status and only `resolved=True` records surface as precedent.
  - Corroboration requires a metric or structural signal, not just a log substring, for actions above LOW risk.
- *Acceptance:* tests for every case in the brief (unauthorized, ambiguous, insufficient, healthy, duplicate approval, expired, concurrent, changed state, exec failure, verify failure, network failure, restart mid-flight), all fail-closed.
- *Effort:* L (2–3 days).

**G5. Regression protection for historical results** [V]
- `benchmarks/*_live/` and `benchmarks/*.json` are **gitignored** (`.gitignore:38,41`), so the headline numbers in `PRODUCTION_RESULTS.md` can't be reproduced from the repo.
- *Fix:* commit a frozen, hashed snapshot `benchmarks/frozen/production_2026-12-01.jsonl` (no secrets inside; verify first). Add a test that recomputes the summary table from it, plus offline regression tests that V1/V1+ still score 66/79 on `production` and 79/100 on `devops`.
- *Effort:* S.

### P1 — High

**G6. Router design and tuning integrity** [V]
- The router's cheap tier is **plain V1 (66%)** (`registry.py:137`), not the stronger V1+ (79%).
- Thresholds (0.7 confidence, complexity 2) were chosen with the production catalog visible. There is **no dev/test split**, so any live router number would be tuned-on-test.
- *Fix:*
  - Make the cheap tier configurable, defaulting to V1+.
  - Routing signals: signature match, deterministic evidence sufficiency, telemetry gaps, contradiction (signature disagrees with the metric fault), anomalous-service count, and a novelty indicator (anomaly without a signature).
  - Escalation target is **V4** (the only arch with a measured edge). V3 is never selected; V5 is a deployment variant of V4, not a router tier.
  - Pre-register the cost/quality objective (e.g. maximize accuracy − λ·cost subject to healthy FP ≤ x).
  - Tune λ and thresholds on a **dev split**, freeze them, evaluate once on held-out.
  - Compare rule-based routing with a calibrated logistic router over the same features. Keep it only if it wins on dev.
- *Acceptance:* routing correctness, escalation, unnecessary escalation, missed escalation, cost, P50/P95, healthy FP — all reported on held-out only, with dev results shown separately.
- *Effort:* M–L.

**G7. No dev / held-out split; small n; single runs** [V]
- 47 cases, healthy n=4, 1 repeat, no CIs.
- *Fix:*
  - New independent generators (different seeds plus **new mechanism wording**) → `dev` (~60) and `test` (~60), frozen and hashed.
  - The historical 47-case suite stays untouched.
  - Add Wilson CIs, and ≥3 repeats on a stratified subset for nondeterminism.
  - New families: missing telemetry, contradictions, distractors, cascades, multi-fault, prompt injection in logs, remote-agent failure, MCP tool failure.
- *Leakage guard:* a test asserting no ground-truth token (mechanism name, `expected_*`) appears in any incident description, tool output or prompt (only the anonymized id and symptom).
- *Effort:* M.

**G8. V4 vs V5 fairness — they're not yet identical** [V]
- V5 specialists use the **default model** (`agent_server.py:200`, `build_chat_model(settings.llm)`), while V4 specialists use `fast_model`. These diverge whenever `MODEL_FAST` is set.
- The V5 critic's prompt layout differs from V4 (re-collected evidence placed before the findings; "Hypothesis:" vs "Proposed hypothesis:").
- The V5 recollect finding text drops the critique reason.
- About 250 lines are copy-pasted between `v4_langgraph.py` and `v5_a2a.py` (collect, RCA, critic, status), which guarantees future drift.
- *Fix:* extract a shared `investigation_core.py` (evidence collection, prompt builders, status logic) used by V4, V5 and the A2A specialists. Specialist "transport" becomes an injected strategy (in-process vs A2A). Add a golden test that asserts byte-identical prompts for V4 and V5 given the same state.
- *Acceptance:* the prompt-equality test passes. The only diff between V4 and V5 is transport (proven by test). Any production-only difference is benchmarked separately.
- *Effort:* M.

**G9. A2A client reliability and security** [V]
- `_send_once` (`client.py:99-103`) **opens a new httpx client and re-fetches the Agent Card on every attempt**. There's no connection pooling, and discovery latency is counted as transport overhead.
- **The bearer token is sent to whatever URL the Agent Card advertises.** The card isn't validated against a trusted host allowlist, so a spoofed card redirects the credential (credential exfiltration / SSRF).
- `header != f"Bearer …"` (`agent_server.py:172`) is not constant-time.
- `asyncio.get_event_loop()` inside a coroutine (`client.py:70`) is deprecated.
- No cancellation is propagated to remote tasks on timeout.
- Retries on timeout re-send the task with no idempotency key (duplicate remote LLM spend).
- *Fix:*
  - Cache the card per endpoint; pin it to the configured origin (reject a card whose interface URL host:port ≠ configured).
  - One pooled `AsyncClient` per specialist.
  - `hmac.compare_digest`.
  - `get_running_loop`.
  - On timeout, call the SDK's `cancel_task`.
  - Reuse `message_id` on retry so the server can dedupe.
  - Auth upgrade: short-lived **HS256/ES256 JWT** per call (`aud`=agent name, `exp` ≤ 60 s, `jti` replay cache, `scope`=skill id), signed with a key from env. No IdP is built; docs describe OIDC client-credentials/mTLS for production. Needs **one small dependency (PyJWT)**, pending approval; the stdlib-HMAC alternative needs no dependency but is less standard.
- *Acceptance:* tests for spoofed card, wrong audience, expired token, replayed jti, wrong skill scope (all → 401/403), cancellation on timeout, and pooled-connection reuse.
- *Effort:* M.

**G10. MCP is not consumed** [V]
- *Fix:* an optional `McpTelemetrySource` implementing the existing `TelemetrySource` protocol over an MCP `ClientSession` (stdio first; Streamable HTTP optional), selected by `OPSPILOT_TOOLS__TRANSPORT=direct|mcp`. Direct stays the baseline.
- No new MCP server or tools. Make `get_service_logs.limit` bounded.
- Measure per-call overhead, error rate, and diagnosis parity (same outcomes on the offline suite).
- *Acceptance:* the full offline suite run via the MCP transport gives **identical** V1/V1+ results to direct, plus an overhead table and a fault-injection test (MCP server killed → typed error → never VALIDATED).
- *Effort:* M.

**G11. Durable execution** [V]
- The benchmark and API use `InMemorySaver`. Only the V4 SQLite resume is tested; V5 has none.
- *Fix:* a profile switch `memory|sqlite` (Postgres documented and optional, not run locally). V5 resume test. Unique `thread_id` = incident_id + run_id (already partly done) plus a concurrency test.
- *Effort:* S–M.

### P2 — Medium

- **G12. API hardening** [V]:
  - `x_api_key != expected` (`app.py:82`) is not constant-time.
  - `/scenarios` is **unauthenticated and returns `expected_root_cause`** (`app.py:109`). That's the answer key on a public route; harmless today, but a leakage foot-gun.
  - `/incidents?limit` is unbounded (`:159`).
  - No request-size limit, no rate limiting, no `/v1` versioning, no structured error model.
  - Every `/diagnose` request rebuilds and recompiles the graph.
  - *Fix:* constant-time compare; auth plus ground-truth stripping on `/scenarios`; `Query(le=100)`; body-size middleware; simple token-bucket rate limit; `/v1` prefix (old routes kept as aliases); cached architecture instances.
- **G13. Retrieval** [V]: memory and runbooks are only written to the audit log and never feed reasoning. *Recommendation:* first measure whether **BM25 hybrid** (stdlib/`rank_bm25`-free implementation) over runbooks/incidents helps, using a small labeled retrieval set. **Defer pgvector**: it needs embeddings (billable, or a local model that's heavy on 8 GB) and Postgres. Build it only if the BM25 eval shows a gap that semantic retrieval could close.
- **G14. Tracing** [V]: Langfuse covers LLM calls only. There's no trace context across orchestrator → A2A → specialist. *Fix:* optional OpenTelemetry (already transitively installed) with W3C `traceparent` propagated in A2A message metadata, spans for router decision, tool and MCP calls, A2A delegation, approval and execution. Prometheus counters for routing, retries, timeouts and approvals. A redaction processor, plus a test that no secret appears in exported attributes.
- **G15. Hygiene** [V]:
  - `build_chat_model` and `configure_observability` write `os.environ` (`langchain_model.py`, `observability.py:35`), against the CLAUDE.md "only settings touches env" rule. LiteLLM needs it, so document it as the single sanctioned exception or pass `api_key=` explicitly.
  - Legacy a2a tracing deprecation warning.
  - CI lacks frontend build, `docker build`, and `pip-audit`.
  - Dockerfile runs as root.

### P3 — Final
- **G16. Dashboard:** add V5, routers, abstention/healthy, and approval-flow panels with measured/estimated/simulated/pending/historical badges. Data generated only from frozen reports (existing drift test extended).
- **G17. Docs:** stale statements, e.g. CLAUDE.md "Four benchmarked architectures" (there are now 8 ids), and V5_A2A.md "bearer only". A per-component walkthrough with the 18 fields requested, and a capability matrix with Implemented/Partial/Proposed/Deferred/N/A and test-vs-live verification.

---

## 3. Keep unchanged
- V1, V1+, llm_single, V2, V3, and the historical V4 code paths and their recorded results (enhanced versions get new ids, e.g. `v4` stays and `v4e` is the evidence-gated variant, so old numbers stay reproducible).
- The 100-case DevOps catalog, 13-case challenge suite, 47-case production suite, and all ground truth.
- LiteLLM provider independence; mock provider; offline CI; deterministic authorizer; least-privilege executor; content-hash `action_id`; fail-closed critic; V5 topology (2 remote specialists, local RCA and critic).

## 4. Unnecessary / unjustified (recommend NOT building)
- **V6**: no new architectural requirement.
- **Distributing RCA and critic** over A2A: more services, no new property demonstrated.
- **Kubernetes, Redis, message queues, cloud deploy**: no concrete requirement; they'd exceed 8 GB.
- **pgvector/Postgres by default**: optional at most, gated on a measured BM25 gap (G13).
- **Custom IdP / OAuth server**: JWT verification against a configured key is enough; document OIDC.
- **Promoting V3 into the router**: it's measured as strictly dominated. Keep it as a research baseline.
- **Streaming partials from specialists**: findings are single artifacts, so streaming adds nothing measurable.

## 5. Implementation phases and dependencies

```
A (P0 safety net)   G5 frozen results + regression tests ──┐
B (P0 accuracy)     G1 abstention + G2 scoring split ──────┼─► E (router) G6 ─┐
C (P0 V5 stability) G3 container root cause ─► D G8 shared core + G9 A2A ──────┼─► F live benchmarks (gated)
G (P0 remediation)  G4 two-stage, durable approvals ───────┘                    │
H (P1) G7 dev/test datasets ── required by E and F ─────────────────────────────┘
I (P1) G10 MCP client · G11 durable checkpointing
J (P2) G12 API · G13 retrieval eval · G14 tracing · G15 hygiene
K (P3) G16 dashboard · G17 docs + interview walkthrough
```
- A first (protects history). H before E/F (no tuning without a split). C before the live V5 runs. D before any V4-vs-V5 claim.

## 6. Effort and resources (8 GB M1, Colima 2 CPU / 3 GB)

| Phase | Effort | RAM peak | LLM calls |
|---|---|---|---|
| A, B, H, G, D | ~5–7 working sessions | host only | 0 (mock) |
| C | 1–2 sessions | 2 containers ≈ 640 MB | 0 (mock provider in container) |
| E | 2 sessions | host | 0 offline; live in F |
| F | spread over several days (500 RPD) | host + 2 containers | see §8 |
| I, J | 3–4 sessions | +MCP subprocess | 0 |
| K | 2–3 sessions | — | 0 |

## 7. Acceptance criteria (global)
- `make check` green at every commit; test count only goes up; offline tests need no keys.
- Historical tables recompute from frozen snapshots exactly.
- Every new claim links to a committed report with n, repeats, CI, failures and incomplete runs.
- Security controls fail closed (tests): bad token, spoofed card, replayed grant, expired grant, comms failure, never VALIDATED.

## 8. Approvals required before I proceed
1. **Approve this plan** (or reorder/trim) and the branch `phase-15-audit-enhancement`.
2. **Colima container runs** for G3 diagnosis (local only, mock LLM, $0).
3. **New dependencies:** `PyJWT` (G9). Optional later: `opentelemetry-sdk`/exporter (G14; partially present transitively). No others planned.
4. **Live LLM calls (quota-bound, $0 on free tier but count against 500 RPD):**
   - finish V2 tail: ~18 cases × ~6 calls ≈ 110;
   - routers on the held-out split: ~60 cases × 3 routers × ≤5 ≈ 900 worst case;
   - V4 vs V5 enhanced: 2 × 60 × ~5 ≈ 600, plus repeats.

   Total is about 1.6–2k calls → **4–5 days of quota on Gemini**, or a Groq key for cross-model validation. Each batch is asked for separately.
5. **Committing a frozen snapshot** of `outcomes.jsonl` (I'll check it contains no secrets first).
6. **No push, merge or deploy** until you say so.
