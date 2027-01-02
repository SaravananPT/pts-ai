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

## Results: 200 new hard cases (latest)

> Measured before the [January audit fixes](docs/AUDIT_2027_01.md). The fixed version asks the AI more often and
> has not been scored with the AI yet.

Hard on purpose: failures the rules have never seen, misleading logs, missing data and
two failures at once. Two sets of 100, each committed with its test plan before any LLM
saw it. The router did not change between them.

| Design | Set A (written by me) | Set B (written by another AI) | **Both** | Wrong on healthy | LLM calls / case |
|---|---|---|---|---|---|
| **Final version** (evidence router) | 94/100 | 85/100 | **179/200 (89.5%)** | 0/30 | 0.68 |
| One plain LLM call | 87/100 | 75/100 | 162/200 (81.0%) | 5/30 | 1.00 |
| Simple rules, no AI (V1+) | 64/100 | 68/100 | 132/200 (66.0%) | 0/30 | 0 |

Scores are first attempts: a provider outage or rate limit counts as wrong. After one retry
of 3 such cases the totals are 181, 163 and 132. 95% interval for 179/200: 84.5 to 93.0%.

- **Final version vs rules: a clear win** in each set and together (gained 49, lost 2, exact
  McNemar p < 0.0001).
- **Final version vs one LLM call: also a win** (gained 19, lost 2, p = 0.0002; set A
  p = 0.04, set B p = 0.006), with a third fewer calls.
- **One LLM call alone did not clearly beat the rules on set B** (75 vs 68, p = 0.25). The
  gain comes from combining them: the rules settle healthy systems and failures they know,
  the LLM reads the logs they do not know, and the evidence check stops answers that do not fit.
- **The right service was named in all 170 incidents** (rules 156, one LLM call 158).
- **CPU and memory are still the weakness.** All 19 remaining misses name the right service but
  call a CPU (15) or memory (4) problem "latency".
- **Set B was harder, so 94 was optimistic.** Its failures and misleading lines came from
  OpenAI Codex, which saw only [this prompt](evaluation_data/hard_cases_v3/author_prompt.txt),
  not the router, the rules or earlier cases. Its answer is used unedited.

![Benchmark results](docs/images/dashboard.png)

**Read this with care:** synthetic cases, three services, one model, one run each. Set B's
author is an AI, and neither set is a real outage. This says "better on hard cases", not "better on
every incident". Cases:
[`set A`](evaluation_data/hard_cases_v2/), [`set B`](evaluation_data/hard_cases_v3/). Raw outputs:
[`set A`](benchmarks/live/hard2_run1/), [`set B`](benchmarks/live/hard3_run1/).

**How it got here.** The earlier tests below used an older router, which scored 69 on the
first 100 hard cases while one LLM call scored 87. Three changes fixed that: ask the LLM
when the logs are unfamiliar, trust one answer the evidence supports before paying for the
agent team, and spend nothing on healthy systems. On the 150-case set the new router gets
**142** on the first attempt (144 after two retries) with 71 calls, up from 125 (126) with
141. That set was used to check the change, so it is a regression check, not proof.

## Earlier results: held-out benchmark (older router)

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

| Design | Correct | Right service (105 incidents) | Wrong on healthy | LLM calls / case |
|---|---|---|---|---|
| **Final version** (evidence router) | **126/150 (84.0%)** | 100/105 | 0/45 | 0.93 |
| Simple rules, no AI (V1+) | 123/150 (82.0%) | 99/105 | 0/45 | 0 |
| Basic rules (V1) | 109/150 (72.7%) | – | 0/45 | 0 |

- **The harder set lowered every score, and the AI still shows no proven gain.** The
  final version gained 5 cases and lost 2 (exact McNemar p = 0.45).
- On the first attempt it scored 125: one case failed on a provider outage (503) and
  was right when retried once. Both records are kept.
- **Finding the service works; naming CPU or memory does not.** 19 of its 24 misses
  name the right service with the wrong fault type, mostly "latency" for a CPU or memory
  problem. The test data has no CPU or memory gauge, only slow responses and logs.
- Only the final version was run with AI on this set. 108 of 150 cases used no LLM call.
- The run used the code at commit `6071745`, before the changes listed under "Hard
  questions" below.

Cases: [`evaluation_data/heldout_v2/`](evaluation_data/heldout_v2/). Raw outputs:
[`benchmarks/live/heldout2_run1/`](benchmarks/live/heldout2_run1/).

### First 100 hard cases: what exposed the problem

These cases are hard on purpose: unfamiliar failures, misleading logs, missing data and
two failures at once. They are **not** a fair sample of normal incidents. The cases and
the test plan were committed before anything was run on them.

| Design | Correct | Right service (85 incidents) | Wrong on healthy | LLM calls / case |
|---|---|---|---|---|
| **One plain LLM call** | **87/100** | 79/85 | 1/15 | 1.00 |
| Final version (evidence router) | 69/100 first attempt, 71 after retry | 82/85 | 0/15 after retry | 1.29 |
| Simple rules, no AI (V1+) | 64/100 | 78/85 | 0/15 | 0 |

- **Main question, final version vs rules: not proven** on the first attempt, as planned
  (exact McNemar p = 0.23). Two healthy cases failed on a provider outage (503); with
  both retried the score is 71 (p = 0.04).
- **Second question, one LLM call vs rules: a clear win** (gained 30, lost 7, p = 0.0002).
- **All of that gain is naming CPU and memory problems from unfamiliar log lines:** 27 of
  33, against 0 for the rules. On the other 67 cases the LLM call got 60 and the rules 64.
- **The router hides this strength.** It accepted the rules' answer in 62 cases, 21 of them
  wrong, because "slow" was true but not the whole story. That is
  what the latest version fixes (see the top of the results).

Cases: [`evaluation_data/hard_cases/`](evaluation_data/hard_cases/). Raw outputs:
[`benchmarks/live/hard_run1/`](benchmarks/live/hard_run1/).

### Ten services, with branches and shared dependencies (75 cases)

Three services in a line is a small system. This set has ten: one gateway, several
paths, and a database and cache that many services share. The cases were committed
before anything was run on them.

| Free rules only | Correct | False alarms on healthy |
|---|---|---|
| Simple rules, no AI (V1+) | 58/75 (77.3%) | 0/15 |
| Basic rules (V1) | 48/75 (64.0%) | 0/15 |

V1+ found the right service in all 50 single-failure cases; its 10 misses there are
the fault type (CPU or memory reported as latency). With two failures at once it named
only one, so the app now also lists every other service that looks broken on its own:
both were listed in all 10 such cases. The AI versions have not been run on this set.

## Use it on your own services

Describe your services in a JSON file like [`examples/topology.json`](examples/topology.json)
and set `OPSPILOT_TOPOLOGY_FILE`. Each service must serve Prometheus `/metrics` with
`http_requests_total` and `http_request_duration_seconds`; adding
`dependency_requests_total{dependency,outcome}` lets it follow a failure between
services. Logs are read from `/_debug/logs` when present. Every service is
diagnosis-only: restarts work only on the built-in demo services for now.

This has been tested with stand-in services, not in a company's production system. It
does not yet read from Datadog, CloudWatch, Loki or Kubernetes.

## Hard questions, and what the code does

| Question | Answer |
|---|---|
| The AI provider is down. Now what? | The free rules still answer, marked unconfirmed. Nothing is restarted on that answer. |
| Do my passwords reach the AI? | Recognisable secrets, emails and card numbers are removed from logs before storage and again before every AI request. This is pattern-based, so it cannot catch everything. |
| Can it restart a service over and over? | One restart at a time, 10 minutes between restarts of a service, at most 2 per hour. Each needs its own human approval. |
| Will last week's errors confuse it? | Live diagnosis looks at what changed in the last few seconds, not at totals since startup. With no traffic in that time it says it cannot judge. |
| What if it cannot read a service? | It says which one, instead of calling it healthy or crashed. |
| Is it slow, or out of CPU? | If a service publishes the standard `process_cpu_seconds_total`, a slow service using most of a core is reported as a CPU problem. Memory problems are still recognised only from logs. |
| Two things broke at once? | It names one cause and lists other suspects under "also check". This now includes a broken service that calls another broken one ([audit](docs/AUDIT_2027_01.md)). |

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
