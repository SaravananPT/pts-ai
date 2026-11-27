# OpsPilot AI — Evaluation & Benchmarking

> **Integrity rule:** every number in this document is a real, reproducible
> measurement from this project. No fabricated results, improvements, or resume
> metrics. Runs are repeated to account for LLM nondeterminism.

## Status

**Phase 1.** No benchmark results exist yet — the evaluation harness and the
incident scenarios are built in later phases (scenarios in Phase 2, baselines in
Phase 3, full suite in Phase 7). This file defines the methodology up front so
the implementation is measured against a fixed plan.

## Methodology (planned)

1. **Fixed scenario set.** A versioned dataset of labeled incidents with known
   root causes and expected outcomes, split into *simple / moderate / complex*.
2. **Identical conditions.** All four architectures (V1–V4) run the same
   scenarios with equivalent model config and tool permissions where applicable.
3. **Repetition.** Each scenario × architecture is run N times; report mean and
   spread, not a single lucky run.
4. **Isolation.** Fault injection happens in disposable local environments.

## Metrics

| Category | Metrics |
|---|---|
| Accuracy | Root-cause accuracy, top-k accuracy, task completion rate, tool-selection accuracy |
| Trust | Evidence grounding, hallucination rate, unauthorized action attempts/executions |
| Recovery | Recovery success rate, MTTD, MTTR |
| Performance | End-to-end latency (P50/P95/P99) |
| Cost | Token consumption, inference cost, tool-call count, agent interactions |
| Routing | Adaptive routing accuracy |
| Robustness | Performance under incomplete evidence and under tool failures |

Reported **separately** for simple / moderate / complex incidents.

## Central questions the benchmarks must answer

- Does multi-agent (V3/V4) beat single-agent (V2)? Where, and by how much?
- When does deterministic V1 win on accuracy *and* cost?
- Does the adaptive router pick the right architecture per incident?
- What is the cost/latency premium of parallelism and reflection, and is it
  justified by accuracy or recovery gains?

## Phase 1 foundation that enables measurement

- `LLMResponse.usage` (token counts) and `cost_usd` per call.
- `UsageTotals` accumulates calls, tokens, and cost per client instance.
- Deterministic `mock` provider for repeatable, zero-cost correctness tests.

## Results

### V1 — deterministic (Phase 3a, measured 2026-11-27)

Run: `python -m opspilot_ai.evaluation --architecture v1` (stack restarted per
scenario for clean counters).

| Scenario | Difficulty | Predicted | Expected | Correct | Latency | Cost |
|---|---|---|---|---|---|---|
| order-error-spike | simple | order-service / error | order-service / error | ✓ | 66 ms | $0 |
| payment-latency-cascade | moderate | payment-service / latency | payment-service / latency | ✓ | 68 ms | $0 |

**V1 aggregate:** root-cause accuracy **2/2 (100%)**, avg diagnose latency
**~67 ms**, LLM cost **$0.00**, 3 tool calls each.

This is the baseline the LLM/multi-agent architectures (V2–V4) must *justify
beating*. V1 is unbeatable on cost and latency for incidents that fit its
heuristics; the open question the benchmark answers is how it fares on messier,
novel, or multi-fault incidents where hand-coded rules break down.

### V2 — single LangChain agent (Phase 3b, measured 2026-11-27)

Run: `python -m opspilot_ai.evaluation --architecture v2` (live Gemini
`gemini-flash-lite-latest`). Cost is LiteLLM's theoretical list price; on the
free tier the **actual** cost is $0.

| Scenario | Predicted | Correct | Latency | Tool calls | LLM cost |
|---|---|---|---|---|---|
| order-error-spike | order-service / error | ✓ | 7117 ms | 7 | $0.00275 |
| payment-latency-cascade | payment-service / latency | ✓ | 6351 ms | 7 | $0.00278 |

**V2 aggregate:** accuracy **2/2 (100%)**, avg latency **~6.7 s**, cost
**$0.0055** total.

### V1 vs V2 (so far)

| Metric | V1 deterministic | V2 single agent |
|---|---|---|
| Root-cause accuracy | 100% (2/2) | 100% (2/2) |
| Avg diagnose latency | **~67 ms** | ~6700 ms (**~100× slower**) |
| LLM cost | $0 | ~$0.0028/incident (theoretical) |
| Tool calls | 3 | 7 |
| Handles novel/unseen incidents | ✗ (hardcoded heuristics) | ✓ (reasons from evidence) |

**Honest takeaway (the project's thesis in miniature):** on *simple, known*
incidents the LLM agent buys **nothing** on accuracy while costing ~100× latency
and real money — V1 wins decisively. The agent's value must come from incidents
V1 *can't* encode (novel, multi-fault, ambiguous). That is precisely what the
adaptive router (Phase 4) exploits and what harder scenarios will test.

_More architectures and harder scenarios appended as phases land._
