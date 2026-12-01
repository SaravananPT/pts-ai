# OpsPilot AI — Evaluation & Benchmarking

> **Integrity rule:** every number in this document is a real, reproducible
> measurement from this project. No fabricated results, improvements, or resume
> metrics. Runs are repeated to account for LLM nondeterminism.

> **⚠️ Phase 9 re-measure pending (2026-11-28).** Phase 9 fixed a benchmark
> answer-leakage defect (P1-9): earlier LLM runs were handed the scenario *title*
> (e.g. "Payment latency causes a checkout cascade"), which names the root cause.
> The LLM accuracy numbers below (V2/V3/V4/router) were measured **before** that
> fix and are therefore **optimistic and pending re-measurement** on anonymized,
> symptom-only incidents. They are retained here, clearly marked, until an
> approved live re-run replaces them — not deleted and not silently edited.
> V1 (deterministic, no prompt) and all latency/cost figures are unaffected.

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

- **When does agentic AI beat strong deterministic automation AND a single LLM
  call?** (Phase 13; the `llm_single` baseline is the control.)
- Does multi-agent (V3/V4) beat single-agent (V2)? Where, and by how much?
- When does deterministic V1 win on accuracy *and* cost?
- Does the adaptive router pick the right architecture per incident?
- What is the cost/latency premium of parallelism and reflection, and is it
  justified by accuracy or recovery gains?

> **Suites.** `core`/`held-out` = live sim. `devops` = historical 100-case
> signature catalog (reference; V1 79 / V1+ 100 — preserved, not changed).
> `challenge` = curated hard families. **`production`** = behavioural catalogue
> (Phase 13): telemetry derived from failure *mechanisms*, known+unseen+healthy,
> with false-positive / abstention / evidence-correctness / remediation-safety
> metrics. Full detail: [`PRODUCTION_INCIDENT_CATALOG.md`](PRODUCTION_INCIDENT_CATALOG.md).
> **Live LLM results measured** (`gemini-flash-lite-latest`) — see
> [`PRODUCTION_RESULTS.md`](PRODUCTION_RESULTS.md). Headline: no LLM architecture
> beats deterministic V1+ (79%) overall; a single LLM call ties deterministic
> (both 47% on unseen); V4 (parallel+critic) is the *only* architecture to beat
> deterministic on **unseen** mechanisms (71% vs 47%) but over-reasons on known
> ones; every LLM path fabricates root causes on healthy systems (25–100% FP) vs
> 0% deterministic. V2 partial (quota) + routers pending the next quota window.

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

### Phase 4a — all four* + adaptive router (measured 2026-11-27)

*V4 (LangGraph) lands in Phase 4b; this is V1, V2, V3, and the router.*

Three scenarios: `order-error-spike` (simple), `payment-latency-cascade`
(moderate), `payment-slow-degradation` (hard — soft latency under the timeout,
so there is **no failure trail**; defeats deterministic failure-walking).

| Architecture | Accuracy | Avg latency | Total cost | Notes |
|---|---|---|---|---|
| V1 deterministic | **2/3 (67%)** | **66 ms** | **$0** | blames api-gateway on the hard case |
| V2 single agent | 3/3 (100%) | 3462 ms | $0.0051 | autonomous tool loop (5–8 tool calls) |
| V3 sequential | 3/3 (100%) | 2375 ms | $0.0025 | 2 focused LLM steps — cheaper + faster than V2 |
| **adaptive router** | **3/3 (100%)** | **1225 ms** | **$0.0016** | V1 on easy (60–74 ms, $0); escalate hard → V2 |

**Findings (measured, not asserted):**
1. **V1 fails the hard scenario** exactly as predicted: with no errors/timeouts to
   trace, it stops at the entry service (api-gateway) instead of the true origin
   (payment). Hand-coded failure-walking cannot see "soft" degradation.
2. **All LLM architectures (V2, V3) get it right** — they reason that payment is
   the deepest service with high latency and no slow downstream. This is the
   concrete case where LLM reasoning earns its cost.
3. **The router dominates on cost-efficiency:** same 100% accuracy as V2/V3, but
   it spends $0 and ~70 ms on the two easy incidents and only pays for the LLM on
   the one that needs it — ~⅓ the latency and ⅓ the cost of always-on V2.
4. **V3 < V2 on cost/latency:** a fixed 2-step pipeline beat the autonomous loop's
   exploratory 5–8 tool calls while matching accuracy — more agents/steps is not
   automatically better; structure helped here.

**Limitations (honesty):** single run per cell (LLM output is nondeterministic —
Phase 7 will repeat and report variance); only 3 scenarios so far; costs are
LiteLLM theoretical list prices (free-tier actual = $0).

### Phase 4b — V4 LangGraph added; all four + router (measured 2026-11-27)

V4 = `StateGraph`: supervisor → **parallel** telemetry + dependency agents →
root-cause → **critic** (bounded re-investigation). Same 3 scenarios.

| Architecture | Accuracy | Avg latency | Total cost | Character |
|---|---|---|---|---|
| V1 deterministic | 2/3 (67%) | 66 ms | $0 | fails hard case |
| V2 single agent | 3/3 (100%) | 3462 ms | $0.0051 | autonomous loop |
| V3 sequential | 3/3 (100%) | 2375 ms | $0.0025 | fixed 2-step pipeline |
| V4 LangGraph | 3/3 (100%) | 3861 ms | $0.0047 | parallel + critic |
| **adaptive router** | 3/3 (100%) | **1225 ms** | **$0.0016** | V1 easy, escalate hard |

**The key finding — "more agents is not automatically better" (measured):**
V4 is the **slowest** of the LLM architectures yet adds **zero accuracy** over
V2/V3 on these incidents. (On cost it is close to V2 — $0.0047 vs $0.0051 here —
so it is *not* the most expensive; V2's autonomous tool loop edges it out. The
earlier claim that V4 was "the most expensive" was wrong and is corrected.) V4's
machinery (parallel specialists, a critic, bounded re-investigation) only pays
off on incidents that are genuinely hard enough to need cross-checking and
multiple viewpoints — which the current 3 scenarios are not. This is the
disciplined, honest conclusion the project exists to produce: **justify
complexity with evidence, don't assume it.**

- V3 (fixed pipeline) remains the cheapest/fastest LLM option here.
- The **adaptive router** still dominates overall: full accuracy at ~⅓ the cost
  and latency of any always-on LLM architecture.

**Next (Phase 7 rigor):** add multi-fault / ambiguous / incomplete-evidence
scenarios where V4's critic and parallelism can actually earn their cost, and
repeat every cell N times to report variance (single runs here).

_All four architectures (V1–V4) + adaptive router are now implemented and
benchmarked end-to-end against a live Gemini model._

### Stratified fair-comparison subset (`--stratify`)

For the gated live LLM run, use `--suite devops --stratify 2`: it selects a
deterministic, seeded, class-balanced subset (N per incident class — `2` →
12 incidents across the 6 classes) and runs the **identical** subset against
every architecture. This keeps the LLM comparison fair (same incidents, balanced
across classes) and within the free-tier budget (~210–260 calls; see ADR-0012).
Deterministic archs (`v1`, `v1_log_rules`) can still run the full 100 for free.

### Note on `--architecture all` burst runs vs. free-tier rate limits

The authoritative numbers above come from **clean, per-architecture** runs. A
single `--architecture all --repeats 1` burst (5 architectures × 3 scenarios in
quick succession) can trip the **Gemini free-tier rate limit**, causing some
LLM cells to error. The benchmark runner is hardened to record such a cell as a
*miss* and continue (so a run always completes), but the resulting
`benchmarks/report.json` from a rate-limited burst **understates** V3/V4 (they
show fewer LLM calls and lower accuracy than their true, un-throttled results).

Reproduce clean numbers by running one architecture at a time
(`make bench ARCH=v3`) or by pacing runs within the free-tier RPM. This is a
free-tier constraint, not an architectural result — and a good reminder to
separate *measurement artifacts* from *measured truth*.

### Expanded scenario set (6 scenarios)

Added `order-crash` (crash → unreachable service), `payment-error-cascade`
(5xx vs. timeout), and `multi-fault-order-masks-payment` (two simultaneous
faults where the upstream error masks a downstream latency). V1 deterministic now
scores **5/6 (83%)** — it correctly handles crash (via connection-error /
unreachable → crash), 5xx vs. timeout, and the masked multi-fault; the single
case it still fails is `payment-slow-degradation` (soft latency, no failure
trail), which remains the clear motivation for LLM reasoning.

A robustness fix fell out of `order-crash`: the telemetry tool now treats an
**unreachable service as a signal** (`reachable=False` → crash), instead of
throwing when a crashed service can't be scraped.
