# OpsPilot AI — Senior Interview Q&A

Defensible answers grounded in **measured** results from this project (not
assertions). Numbers come from `docs/EVALUATION.md` / `benchmarks/report.json`.

---

### Q: Why multi-agent instead of a single agent?
Only when the incident needs it. **Measured:** on simple/known incidents a single
agent (V2) and the multi-agent graph (V4) both hit 100% accuracy — V4 was the
*most expensive* (~3.9 s, $0.0047) and added nothing. Multi-agent earns its cost
on hard incidents that need parallel investigation and cross-checking (a critic),
not on ones a single reasoning loop already solves. The honest answer is "it
depends, and here's the data."

### Q: Why AI at all instead of deterministic Python?
Deterministic code (V1) is the baseline to beat: **66 ms, $0, 100% on known
patterns.** It only fails when there's no hand-coded rule — e.g. the
`payment-slow-degradation` case (latency under the timeout, no failure trail),
where V1 wrongly blamed the entry service and LLM architectures correctly
reasoned to the deepest slow service. So: deterministic where it suffices, AI
where reasoning over novel/ambiguous evidence is required.

### Q: Why an adaptive router?
Because the above means neither extreme is right. The router runs V1 first and
**escalates to the LLM only when V1 is unconfident**. **Measured:** 100% accuracy
at ~1.2 s avg and ~$0.0016 — roughly **⅓ the latency and cost of always-on V2**.
It's the executable form of "match the tool to the problem."

### Q: Why LangGraph over high-level LangChain agents (or CrewAI / AutoGen)?
I needed explicit control: parallel fan-out/fan-in, conditional routing, a
bounded reflection loop, durable state, and human-in-the-loop interrupts.
LangGraph makes those first-class and the execution path *measurable* (vital for
benchmarking) and *testable* (the whole V4 graph is unit-tested offline). CrewAI
is faster for simple role crews; AutoGen shines for conversational agents — both
abstract away the control I needed. And V3 uses **no framework** (a plain loop),
proving I reach for the graph only when parallelism/loops/state justify it. (ADR-0004)

### Q: Why parallel execution?
Two specialist agents (telemetry, dependency) investigate concurrently and their
evidence is merged via reducers. On a 3-service chain the wall-clock win is
small; the point is it scales to many services/evidence sources where serial
investigation would dominate latency. I report it honestly: no accuracy gain on
current scenarios.

### Q: How do you prevent hallucinated or unauthorized actions?
Hard separation (ADR-0005): the LLM only *proposes*. **Authorization is
deterministic, outside the model** — an explicit `(action_type, target)`
allow-list. Then a **human approves**. Then a **least-privilege executor** runs a
fixed, validated command (can only `docker restart` an allow-listed container; no
string interpolation of untrusted data). Tool output is treated as untrusted
(prompt-injection defense). Every veto path is unit-tested; by construction,
executions of unauthorized actions = 0.

### Q: How do you verify a fix worked?
Not from the fact that the command ran. The verifier reads **fresh telemetry**
after remediation and confirms health/error-rate/latency are within thresholds;
otherwise it reports `resolved=False` and the loop can re-investigate.

### Q: How do you know multi-agent is *actually* better? (evaluation)
A fixed set of labeled scenarios with known root causes, all architectures run
under identical conditions, scored on root-cause accuracy, and compared on
latency/cost/tokens/tool-calls. Runs are repeatable (`--repeats N`) because LLM
output is nondeterministic — a single run is an anecdote. Results are written to
`benchmarks/report.json`, never hand-edited.

### Q: What would you do next / what are the limits?
- Harder multi-fault, ambiguous, incomplete-evidence scenarios (where V4's critic
  should finally pay off) + multi-root scoring.
- Persistent incident memory + runbook retrieval (so past incidents inform new ones).
- MCP tool integration for interoperable tools across process boundaries.
- Cost-aware model routing (cheap model for easy steps, strong model for hard RCA).

### Q: Why Gemini / how is it not locked in?
Everything routes through **LiteLLM** behind an `LLMClient` abstraction; provider
and model are env-config only (`gemini | anthropic | openai | groq | openrouter |
bedrock | mock`). When `gemini-2.5-flash` 404'd on my project, switching the
default model was a **one-line config change** — concrete proof the abstraction
pays off. (ADR-0001/0002)
