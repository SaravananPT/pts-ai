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

Results tables will be appended here starting in Phase 4 (first comparison) and
completed in Phase 7.
