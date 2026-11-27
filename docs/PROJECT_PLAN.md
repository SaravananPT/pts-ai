# OpsPilot AI — Project Plan

Full roadmap. Phase gating is strict: a phase ends only when its code works,
tests pass, docs are updated, and the operator approves proceeding.

## Objective

Build an AIOps platform that investigates distributed microservice incidents,
finds root causes, recommends/executes authorized remediation, and verifies
recovery — and **benchmarks four execution architectures** to show, with real
measurements, when multi-agent orchestration helps and when it does not.

## Execution architectures (benchmark targets)

- **V1** Deterministic Python automation
- **V2** Single LangChain agent + tools
- **V3** Sequential multi-agent
- **V4** Stateful parallel multi-agent (LangGraph)
- **Adaptive router** selects the cheapest architecture able to resolve a given
  incident based on complexity, known patterns, evidence, risk, and cost.

## Phases

### Phase 1 — Project initialization *(in progress)*
Environment inspection; uv + Python 3.12 project; Ruff/mypy/pytest/coverage;
README, CLAUDE.md, docs skeleton; secure env config; typed settings;
**provider-independent LLM layer (LiteLLM, Gemini-first, mock for tests)**;
mocked unit tests. Live inference is opt-in and approval-gated.

### Phase 2 — Infrastructure & data foundation
Lightweight local microservices (start minimal); Docker Compose; health checks;
realistic logs; metrics + distributed tracing; controlled incident simulation;
labeled incident scenarios; monitor local RAM/CPU (8 GB budget).

### Phase 3 — Baseline implementations
V1 deterministic handling; V2 single LangChain agent; investigation tools;
structured incident schemas; baseline accuracy/latency/cost.

### Phase 4 — Multi-agent orchestration
Specialist agents; V3 sequential; V4 LangGraph supervisor; parallel
investigation; conditional routing; hypothesis validation; bounded
reinvestigation; adaptive architecture selection; first benchmark comparison.

### Phase 5 — Advanced agentic capabilities
MCP tool integration; persistent state & memory; runbook retrieval; dependency
graph analysis; checkpointing; human-in-the-loop approval; controlled
remediation; recovery verification; cost-aware model routing.

### Phase 6 — Production engineering
FastAPI backend; authn/authz; audit logging; agent observability; security
guardrails; integration tests; CI/CD; optional lightweight Kubernetes;
reliability & failure-recovery testing.

### Phase 7 — Evaluation & optimization
Run benchmark suite across all four architectures; evaluate adaptive routing;
analyze failures; optimize tokens & latency; generate charts/reports; document
limitations and trade-offs.

### Phase 8 — Portfolio showcase
Interactive incident dashboard; agent execution & evidence visualization;
dependency graphs; timelines; approval/remediation workflows; benchmark
comparisons; architecture diagrams; professional README; reproducible demo;
honest resume bullets from measured results; senior interview Q&A.

## Metrics (Phase 7, measured — never fabricated)

Root-cause accuracy & top-k; task completion; tool-selection accuracy; evidence
grounding; hallucination rate; recovery success; MTTD; MTTR; end-to-end
latency (P50/P95/P99); token consumption; inference cost; tool-call count; agent
interactions; unauthorized action attempts/executions; adaptive routing
accuracy; performance under incomplete evidence and tool failures. Evaluated
separately for simple / moderate / complex incidents, repeated to account for
nondeterminism.

## Resource constraints

8 GB RAM, ~21 GB free disk, Apple Silicon (arm64). Keep the local footprint
small; do not run heavyweight services simultaneously. Prefer one database
(PostgreSQL + pgvector) unless an additional store is justified in an ADR.
