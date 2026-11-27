# OpsPilot AI

**Adaptive Multi-Agent Orchestration Platform for Autonomous Cloud Incident Investigation and Resolution.**

OpsPilot AI investigates distributed microservice incidents, identifies root
causes, recommends remediation, executes *authorized* actions, and verifies
recovery. It is built to answer a hard engineering question honestly: **when is
a multi-agent system actually better than a single agent or plain deterministic
code — and when is it not?**

To answer that, the platform implements and benchmarks **four execution
architectures** against identical, labeled incident scenarios:

| Version | Architecture | Intent |
|---------|--------------|--------|
| **V1** | Deterministic Python automation | Fast, free, exact — the baseline to beat |
| **V2** | Single LangChain agent + tools | One reasoning loop, many tools |
| **V3** | Sequential multi-agent | Specialist agents in a fixed pipeline |
| **V4** | Stateful parallel multi-agent (LangGraph) | Concurrency, routing, reflection |

An **adaptive router** picks the cheapest architecture that can handle a given
incident, so simple incidents never pay for LLMs or multiple agents they don't
need.

> **Status:** Phase 1 (project + provider-independent LLM foundation). See
> [`docs/PROGRESS.md`](docs/PROGRESS.md) for the live status and
> [`docs/PROJECT_PLAN.md`](docs/PROJECT_PLAN.md) for the full roadmap.

---

## LLM provider independence

OpsPilot AI does **not** depend on any single LLM vendor or require an AWS
account. [LiteLLM](https://github.com/BerriAI/litellm) is the unified interface;
provider and model are chosen entirely from environment variables.

- **Default:** Google **Gemini** (`gemini-flash-lite-latest`) — free tier,
  supports tool calling and JSON structured output. (Model ids vary by
  project/tier — list yours via the AI Studio `models` endpoint; some pinned
  ids like `gemini-2.5-flash` can 404 while `*-latest` aliases resolve.)
- **Configurable:** `gemini`, `anthropic`, `openai`, `groq`, `openrouter`,
  `bedrock`, and an offline `mock` provider for tests.
- No provider slug or model id is ever hardcoded inside an agent or tool.

```bash
# Switch providers without touching code:
OPSPILOT_LLM__PROVIDER=groq
OPSPILOT_LLM__MODEL=llama-3.3-70b-versatile
```

---

## Requirements

- macOS / Linux, Python **3.12**
- [`uv`](https://docs.astral.sh/uv/) for dependency management
- An API key for your chosen provider (free Gemini key from Google AI Studio works)

Docker and other stack components are introduced in later phases, only when a
phase needs them.

## Quickstart

```bash
# 1. Install dependencies into a local venv
make install            # == uv sync --extra dev

# 2. Configure environment
cp .env.example .env     # then add your GEMINI_API_KEY

# 3. Run the quality gate (lint + types + tests). Uses mocks — no API calls.
make check
```

All unit tests run fully offline against a **mock LLM** — no API key, quota, or
cost required. A live inference smoke test exists but is opt-in and billable.

## Simulation (Phase 2)

A breakable 3-service e-commerce chain (`api-gateway → order-service →
payment-service`) that emits real logs/metrics and accepts fault injection —
the material the agents investigate. Runs on Docker (Colima), ~140 MB total.

```bash
make sim-up                                   # build + start the 3 services
make sim-smoke                                # healthy checkout end-to-end
make sim-scenario SCENARIO=payment-latency-cascade   # inject an incident
make sim-mem && make sim-down                 # memory, then stop
```

See [`simulation/README.md`](simulation/README.md) and ADR-0003.

## Development commands

| Command | Description |
|---------|-------------|
| `make install` | Create venv and install dev dependencies |
| `make lint` | Ruff linter |
| `make format` | Ruff format + autofix |
| `make typecheck` | mypy (strict) |
| `make test` | pytest |
| `make test-cov` | pytest with coverage |
| `make check` | lint + typecheck + test (the CI gate) |

## Project layout

```
src/opspilot_ai/
  config/     # Typed, env-driven settings (nothing reads os.environ directly)
  schemas/    # Pydantic data contracts (provider-neutral)
  llm/        # Provider-independent LLM client layer (LiteLLM + mock)
tests/        # Fully mocked unit tests
docs/         # PROJECT_PLAN, PROGRESS, ARCHITECTURE, EVALUATION, ADRs
```

Directories are created progressively, as each phase needs them.

## Security

- API keys come from the environment (`SecretStr`); never hardcoded or logged.
- Bedrock (if used) authenticates via the AWS credential provider chain.
- No billable API call is made without explicit operator approval.

See [`CLAUDE.md`](CLAUDE.md) for the full engineering constraints.

## License

MIT — see [`LICENSE`](LICENSE).
