# PTS AI — OpsPilot

**PTS AI · Platform Troubleshooting & Stability** — *Detect. Investigate. Resolve.*
Adaptive Multi-Agent Intelligence for IT Operations.

> **OpsPilot** is PTS AI's first product: an **Adaptive Multi-Agent AIOps Platform
> for Autonomous Incident Resolution**. (PTS AI is the umbrella brand; future AI
> products ship under it. Name/trademark not yet verified.)

OpsPilot investigates distributed microservice incidents, identifies root
causes, recommends remediation, executes *authorized* actions, and verifies
recovery. It is built to answer a hard engineering question honestly: **when is
a multi-agent system actually better than a single agent or plain deterministic
code — and when is it not?**

To answer that, the platform implements and benchmarks **four execution
architectures** against identical, labeled incident scenarios:

| Version | Architecture | Intent |
|---------|--------------|--------|
| **V1** | Deterministic Python automation | Fast, free, exact — the baseline to beat |
| **`llm_single`** | Non-agentic single LLM call | Control: is an agent even needed? |
| **V2** | Single LangChain agent + tools | One reasoning loop, many tools |
| **V3** | Sequential multi-agent | Specialist agents in a fixed pipeline |
| **V4** | Stateful parallel multi-agent (LangGraph) | Concurrency, routing, reflection |
| **V5** | Distributed multi-agent over **A2A protocol** | Interoperability, independent deploy, fault isolation |

An **adaptive router** picks the cheapest architecture that can handle a given
incident, so simple incidents never pay for LLMs or multiple agents they don't
need. V5 keeps V4's reasoning but runs the specialists as **independent
[A2A-protocol](https://a2a-protocol.org/) server containers** the orchestrator
discovers and delegates to over the wire — see [`docs/V5_A2A.md`](docs/V5_A2A.md).
Its value is operational (distribution, fault isolation), not accuracy; the
overhead is measured, not assumed.

> **Status:** V1–V4 + adaptive router implemented and benchmarked live; safe
> closed-loop auto-remediation (authorize → approve → execute → verify); FastAPI
> backend; CI. See [`docs/PROGRESS.md`](docs/PROGRESS.md),
> [`docs/EVALUATION.md`](docs/EVALUATION.md) (results), and [`docs/adr/`](docs/adr/).

## Dashboard

**▶ Live: https://saravananpt.github.io/pts-ai/**

A **React + TypeScript + Tailwind** dashboard (benchmark, architectures,
resolution loop, scenarios, findings) lives in [`frontend/`](frontend/):

```bash
cd frontend && npm install
npm run dev       # dev server
npm run build     # static bundle -> frontend/dist/
```

Theme-aware (light/dark), all real measured data. A no-build, single-file version
is kept at `frontend/public/static.html`.

## Operator console (Phase 15, local)

The default view of `frontend/` is now an **operator console wired to the real
FastAPI backend**. It covers health, the topology graph, incident diagnosis
with any architecture, router decisions, evidence and confidence, remediation
proposals with approve/reject/execute and an audit trail, history, and the
benchmark tables. The historical report above stays at `#report`.

```bash
# offline demo, $0 (mock LLM, replay fixtures)
export OPSPILOT_LLM__PROVIDER=mock OPSPILOT_API_KEY=op OPSPILOT_APPROVER_API_KEY=ap
make api            # http://127.0.0.1:8000
make console        # http://127.0.0.1:5173 → enter keys "op" / "ap"
make api-container-smoke   # the same API as a container (512 MiB, non-root)
```

Phase 15 status, live dev-batch results and limitations:
[`docs/PHASE15_STATUS.md`](docs/PHASE15_STATUS.md). Interview walkthroughs:
[`docs/interview/`](docs/interview/README.md).

## Results (measured, live Gemini)

Four architectures + the adaptive router on identical labeled scenarios
(simple → hard). Full detail and methodology in [`docs/EVALUATION.md`](docs/EVALUATION.md);
raw numbers in `benchmarks/report.json`.

| Architecture | Root-cause accuracy | Avg latency | Cost / incident |
|---|---|---|---|
| V1 deterministic | 67% (fails "soft" degradation) | **66 ms** | **$0** |
| V2 single agent | 100% | ~3.5 s | ~$0.0017 |
| V3 sequential | 100% | ~2.4 s | ~$0.0008 |
| V4 LangGraph (parallel + critic) | 100% | ~3.9 s | ~$0.0016 |
| **Adaptive router** | **100%** | **~1.2 s** | **~$0.0005** |

**Takeaways:** (1) the router matches LLM accuracy at ~⅓ the latency/cost of
always-on LLM by escalating only when cheap deterministic logic is unsure;
(2) the most complex architecture (V4) added **no** accuracy on these incidents —
*complexity must be earned, not assumed*.

### Production-like behavioural benchmark (Phase 13)

The research question: **when does agentic AI beat strong deterministic
automation *and* a single LLM call?** The `devops` fixture catalog can't answer
it (its ground truth is a known log substring, so the deterministic `v1_log_rules`
baseline scores 100/100). The new **behavioural** `production` suite (47 cases,
`make bench SUITE=production`) derives telemetry from failure *mechanisms* — with
realistic held-out mechanisms, conflicting signals, telemetry gaps, multi-cause
incidents and **healthy** no-op cases — and adds a non-agentic **single-call LLM
baseline** (`llm_single`) plus false-positive, abstention, evidence-correctness and
remediation-safety metrics. Measured deterministically ($0):

Measured live on Gemini (`gemini-flash-lite-latest`); `v1`–`v4` + `llm_single`
complete (47/47), V2 partial (quota), routers pending — full detail and honesty
notes in [`docs/PRODUCTION_RESULTS.md`](docs/PRODUCTION_RESULTS.md):

| Architecture | Overall | Known | **Unseen** | Healthy FP | $/incident |
|---|---|---|---|---|---|
| V1 deterministic | 66% | 73% | **47%** | **0%** | $0 |
| **V1+ log rules** | **79%** | **96%** | **47%** | **0%** | **$0** |
| llm_single (1 call) | 68% | 81% | **47%** | 25% | $0.0006 |
| V3 sequential | 53% | 73% | **35%** | 100% | $0.0008 |
| V4 LangGraph (parallel+critic) | 68% | 77% | **71%** | 100% | $0.0016 |

**The honest answer to "when does agentic AI win?"** On this behavioural suite,
**only V4, and only on genuinely *unseen* mechanisms** (71% vs 47%). Everywhere
else the deterministic `v1_log_rules` baseline wins on accuracy **and** cost **and**
latency **and** safety: every LLM path fabricates a root cause on healthy systems
(25–100% false positives) where deterministic abstains perfectly (0%). A single
LLM call adds nothing over deterministic. This is exactly the case for an adaptive
router that escalates to V4 *only* on likely-novel incidents (measured next).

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

## Observability

Optional **Langfuse** LLM tracing (cloud free tier, zero local services). Because
everything routes through LiteLLM, one callback traces every LLM call — tokens,
latency, cost, I/O, errors — across V2/V3/V4. Add `OPSPILOT_LANGFUSE_PUBLIC_KEY`
+ `OPSPILOT_LANGFUSE_SECRET_KEY` to `.env` and it turns on automatically; off
otherwise. See ADR-0007. (Prometheus metrics + structured logs come from the sim.)

## Security

- API keys come from the environment (`SecretStr`); never hardcoded or logged.
- Bedrock (if used) authenticates via the AWS credential provider chain.
- No billable API call is made without explicit operator approval.

See [`CLAUDE.md`](CLAUDE.md) for the full engineering constraints.

## License

MIT — see [`LICENSE`](LICENSE).
