# 3. Adaptive evidence routing (`router_e`, `router_e5`). Status: implemented

> **Updated 2 January 2027.** The rules below are the December version, which the recorded
> 54-case results used. Now: a healthy system costs 0 calls even with an alarming log line;
> a confirmed probe still gets one LLM call when its service wrote logs the rules do not
> know; every unclear case tries one LLM call before the agent team, and that answer is
> accepted when the evidence supports it. Result on 200 new hard cases: 179 correct on the
> first attempt, against 162 for one LLM call and 132 for rules.

**Problem.** The thesis of the project is to show *when* multi-agent is worth its
cost. Running a 4-call multi-agent graph on every incident wastes money on easy
cases. The historical router decided escalation on the probe's confidence alone,
which escalated 21 unnecessary cases and missed 7 per split (dev).

## Source

- `routing/evidence_router.py`:
  - `decide_route(assessment, probe, confidence_threshold=0.7, has_mid=True)`
    is **pure**;
  - `root_candidates()`;
  - `EvidenceRouter.investigate()` runs the tiers and folds the cost of
    escalated tiers into the final diagnosis (`_fold`).
- Tiers:
  1. `deterministic_healthy` (0 LLM);
  2. `deterministic_probe` (V1+, 0 LLM);
  3. `mid` (`llm_single`, 1 call);
  4. `heavy` (v4e, or v5e over A2A).
- `evaluation/routing_eval.py` (CI gate) and `architectures/registry.py`
  (`router_e`, `router_e5`).

## Real decisions (from `examples.json`; offline, 0 LLM)

| Case | Family | Ground truth | Assessment | V1+ probe | Route |
|---|---|---|---|---|---|
| p15-dev-001 | healthy | healthy | healthy, no contradictions | not run | **deterministic_healthy**: "no customer impact, no contradictions" |
| p15-dev-009 | healthy-noisy | healthy | healthy, **1 contradiction** | not run | **heavy**: "1 contradiction(s)" |
| p15-dev-018 | known | payment/latency | 1 candidate (payment) | payment/latency **0.68** | **mid**: "single candidate, probe not confirmed" (0.68 < 0.7) |
| p15-dev-041 | missing-telemetry | payment/latency | 1 candidate | payment/latency 0.73 | **deterministic_probe**: "probe confirmed payment-service/latency" |
| p15-dev-037 | soft-degradation | payment/error | 2 candidates + contradiction | payment/error 0.65 | **heavy**: "1 contradiction(s)" |
| p15-dev-029 | unseen | order/latency | 1 candidate | order/latency 0.81 | **deterministic_probe** |

## Internal working (decision order)

1. Healthy and no contradictions → healthy tier.
2. Insufficient telemetry, any contradiction, or more than one independent root
   candidate → heavy.
3. The probe is accepted only if:
   - its confidence is ≥ 0.7 and the fault is known;
   - its evidence corroborates the fault;
   - it passes the gate;
   - its service is **the single root candidate**.
4. Otherwise mid. The mid answer is accepted only if it passes the gate **and**
   is corroborated; otherwise heavy, with the mid's cost still counted.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none trained | Learned: not applicable |
| `confidence_threshold` | 0.7 | Architecture hyperparameter (fixed before evaluation) |
| Tier ladder | healthy → probe → mid → heavy | Architecture hyperparameter |
| `MAX_MISSED_ESCALATIONS` | dev 2, held-out 1 | Evaluation regression ceiling (CI) |
| Heavy tier | v4e (`router_e`) / v5e (`router_e5`) | Operational configuration (registry) |
| `requests_per_minute` | 15 by default | Inference/API configuration |

## Evaluation

**Deterministic routing** (`routing_eval.json`): is the route decision right?

| | dev new | dev old | held-out new | held-out old |
|---|---|---|---|---|
| Routing accuracy | 72.2% | 48.1% | 74.1% | 51.9% |
| False healthy shortcuts | 0 | 0 | 0 | 0 |
| Missed escalations | 2 | 7 | 1 | 5 |
| Unnecessary escalations | 6 | 21 | 6 | 21 |

**Live** (dev, 1 run, `benchmarks/dev_live/report.json`):

| Architecture | Accuracy | LLM calls/case | List-price cost | Operational failures |
|---|---|---|---|---|
| router_e | 48/54 = **88.9%** [77.8, 94.8] | **1.09** | $0.028 | 0/54 runs |
| v4e (always heavy) | 43/54 = **79.6%** [67.1, 88.2] | 3.69 | $0.086 | 6/60 runs |

- Router tier usage (54 cases): V1+ probe 25 (23 correct), heavy v4e 13 (12), healthy shortcut 10 (10), mid 4 (3), mid→heavy 2 (0 correct, 1 abstained).
- **The CIs overlap, so no accuracy difference is claimed.** What the data
  support is "at least as accurate at about 30% of the calls", on dev, in one run.

## Edge cases and failures

- Missed escalations are all *unseen* mechanisms that V1+ labels confidently.
  No deterministic check can see them; this is a known limit, held in CI by a
  ceiling.
- Healthy-noisy and injection cases cost a heavy run (a contradiction is
  treated conservatively). That is a cost, not a safety error.

## Interview Q&A

- **Why is the probe's confidence not enough?** Confidence ≠ correctness. The
  probe must also be *the only* root candidate and pass the gate. That
  conjunction cut missed escalations from 7 to 2 on dev.
- **Isn't the router tuned on the evaluation set?** The rules and threshold were
  fixed beforehand. Dev was used for development; held-out was evaluated once,
  and its result (74.1%) matches dev.
- **When would you always use the heavy tier?** When the cost of a missed
  escalation dwarfs model cost, e.g. regulated systems. Then set
  `has_mid=False` and lower the threshold.
