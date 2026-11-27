# OpsPilot AI — Progress Log

> Read this first at the start of every session.

**Current phase:** Phase 1 — Project initialization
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

## Pending (Phase 1 close-out)

- [ ] First git commit (awaiting operator preference: commit now vs review first).

## Known notes

- Gemini 3+ emits a deprecation warning for `temperature`/`top_p`/`top_k`
  (still functional); revisit sampling-param handling when it matters.

## Blockers

- None.

## Next steps

1. Operator reviews Phase 1.
2. (Optional) provide `GEMINI_API_KEY` → run approved live smoke test.
3. On approval, begin **Phase 2 — Infrastructure & data foundation**
   (minimal microservice subset + Docker Compose; mind the 8 GB budget).
