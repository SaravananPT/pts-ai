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

To answer that, the platform implements and benchmarks **several execution
architectures** against identical, labeled incident scenarios:

| Version | Architecture | Intent |
|---------|--------------|--------|
| **V1** | Deterministic Python automation | Fast, free, exact — the baseline to beat |
| **V1+** | V1 plus log-signature rules | The strongest free baseline |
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

> **Status:** all architectures, evidence router, human-approved remediation,
> FastAPI backend, operator console and CI gates are built. The live benchmark
> campaign finished on 2026-12-22. See [`docs/EVALUATION_INDEX.md`](docs/EVALUATION_INDEX.md)
> for a component-by-component map.

**[▶ Try an incident in your browser](https://saravananpt.github.io/pts-ai/)** (recorded
benchmark answers, no setup)

![Incident demo](docs/images/demo.png)

## Results: held-out benchmark

54 synthetic cases (37 incidents, 17 healthy systems), frozen before any live
call. Each LLM design ran **once** on Gemini `gemini-flash-lite-latest`.

| Design | Correct | 95% CI | Healthy cases missed | LLM calls / case |
|---|---|---|---|---|
| **Final version** (evidence router) | **51/54 (94.4%)** | 84.9–98.1 | **0/17** | **1.06** |
| Simple rules, no AI (V1+) | 49/54 (90.7%) | 80.1–96.0 | 0/17 | 0 |
| Agent team + evidence check (V4e) | 47/54 (87.0%) | 75.6–93.6 | 0/17 | 3.69 |
| One LLM call | 44/54 (81.5%) | 69.2–89.6 | 2/17 | 1.00 |
| One agent with tools (V2) | 34/54 (63.0%) | 49.6–74.6 | 17/17 | 4.52 |
| Agent team, no evidence check (V4) | 30/54 (55.6%) | 42.4–68.0 | 17/17 | 4.19 |

![Held-out benchmark](docs/images/dashboard.png)

All 14 designs are on the [dashboard](https://saravananpt.github.io/pts-ai/);
raw outputs are in [`benchmarks/live/heldout_run1/`](benchmarks/live/heldout_run1/).

- **More agents did not win.** The original multi-agent design scored below one
  plain LLM call and below free rules.
- **V4e beat V4 on healthy systems, not on incidents.** V4 had to name a service,
  so all 17 healthy cases were scored wrong, although it wrote "none" in 9 of them.
  V4e got all 17 right. Overall it went from 30 to 47 correct (exact McNemar
  p = 0.0015); both solved 30 of the 37 real incidents. If "none" counts as
  healthy, V4 scores 39 and the gain is **not significant** (p = 0.10). V4e changed
  several things at once (a healthy option, prompts, an evidence summary, a final
  check), so this run cannot say which one helped.
- **The final code check rejected no healthy case in this run.** It rejected two V4e
  answers, both on real incidents, for citing evidence that does not exist.
- **The LLM's added value is not proven.** The evidence router beat free rules by
  2 cases (p = 0.63), which is not a significant difference. It gained 3 and lost
  1. In 2 of those 3, two services had failed and the rules had named the other one.
- **The critic's value is not proven.** In V4e it ran on all 37 incidents, asked for
  more evidence twice, and neither request found anything new.

**Limits:** synthetic telemetry, 54 cases, one held-out run, one model. Results
may not carry over to real production incidents.

**Sample size:** using the observed differences, 54 paired cases give about 91%
power for V4 vs V4e as scored, but only about 3% for the evidence router vs V1+, which would
need roughly 460 cases (exact McNemar, 5% level, 80% power). This was calculated
after the run, so it is a planning guide. With 0 false alarms in 17 healthy cases,
the true rate could still be as high as about 20%.

### A second, larger test set (150 cases)

The first 54 cases never fail `api-gateway` and have only 2 CPU and 3 memory cases.
A new set of 150 (45 healthy, 105 incidents) covers every fault type on every
service, with ten new failure types. It was committed before anything was run on it.

| Design | Correct | Wrong on healthy |
|---|---|---|
| Simple rules, no AI (V1+) | 123/150 (82.0%) | 0/45 |
| Basic rules (V1) | 109/150 (72.7%) | 0/45 |

The rules drop from 90.7% to 82.0% here: they missed 15 of
18 CPU cases and 6 of 12 memory cases. **The AI versions, including the final one, have not been run on this set
yet.** Cases: [`evaluation_data/heldout_v2/`](evaluation_data/heldout_v2/).

## Dashboard

**▶ Live: https://saravananpt.github.io/pts-ai/**

A **React + TypeScript + Tailwind** dashboard (benchmark, architectures,
resolution loop, scenarios, findings) lives in [`frontend/`](frontend/):

```bash
cd frontend && npm install
npm run dev       # dev server
npm run build     # static bundle -> frontend/dist/
```

Theme-aware (light/dark). The public site replays recorded incidents; the
operator console needs the local API.

## Operator console (Phase 15, local)

Run locally, `frontend/` opens on an **operator console wired to the real
FastAPI backend**. It covers health, the topology graph, incident diagnosis
with any architecture, router decisions, evidence and confidence, remediation
proposals with approve/reject/execute and an audit trail, history, and the
benchmark tables. The results page is at `#report`.

![Operator console](docs/images/console.png)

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

### A different model for each job

Set these in `.env`; no code changes are needed. Unset means "use the main model".

| Setting | Used by |
|---|---|
| `OPSPILOT_LLM__MODEL` | The one-call step, and the default for everything else |
| `OPSPILOT_LLM__MODEL_FAST` | Telemetry and dependency agents (simple summaries) |
| `OPSPILOT_LLM__MODEL_STRONG` | Root-cause agent and critic (harder reasoning) |

**Every benchmark result above used one model for all agents.** Whether mixing
models is better or cheaper has not been measured.

## Earlier benchmarks (superseded)

The first live run used only 3 scenarios and predates an answer-leakage fix, so
its numbers are no longer quoted here; see [`docs/EVALUATION.md`](docs/EVALUATION.md).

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
latency **and** safety: every LLM path was scored wrong on some healthy systems
(25–100%; V3 and V4 had no "healthy" option) where deterministic abstains perfectly (0%). A single
LLM call adds nothing over deterministic. This is exactly the case for an adaptive
router that escalates to V4 *only* on likely-novel incidents. The held-out
benchmark above measured that.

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
