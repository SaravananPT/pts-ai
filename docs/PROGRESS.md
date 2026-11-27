# OpsPilot AI — Progress Log

> Read this first at the start of every session.

**Current phase:** Phase 2 — Infrastructure & data foundation (core complete)
**Last updated:** 2026-11-27

## Architecture note (supersedes original spec)

The project uses an **LLM-provider-independent** design via **LiteLLM**. The
initial provider is **Google Gemini** (`gemini-flash-lite-latest`, free tier).
**No AWS account or Bedrock access is required.** Bedrock remains a configurable
provider for later. See ADR-0001 and ADR-0002.

> Note: `gemini-2.5-flash` returned 404 on the dev project; `gemini-flash-lite-latest`
> is confirmed working. Model id is env-configurable.

## Completed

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

## Pending (Phase 2 — intentionally deferred, add when needed)

- [ ] Full OpenTelemetry spans (currently lightweight trace-id propagation).
- [ ] More services / fault types / scenarios (expand when agents need them).
- [ ] Phase 3: investigation tools that consume this telemetry + V1/V2 baselines.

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
