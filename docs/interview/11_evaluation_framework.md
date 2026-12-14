# 11. Evaluation framework. Status: implemented (deterministic, replay and live tracks kept separate)

**Problem.** The thesis is "prove *when* multi-agent helps". That needs a fair,
leak-free benchmark that separates reasoning quality from operational
reliability, and never mixes deterministic, retrospective and live numbers.

## Source

- **Datasets.** `evaluation/split_catalog.py::build_split("dev"|"heldout")`
  builds 54 + 54 cases across 9 families: healthy, healthy-noisy, known,
  unseen, conflicting, multi-cause, missing-telemetry, soft-degradation and
  incident-injection. The held-out set is **frozen** (hash-checked); unseen
  mechanisms appear only there and in the unseen family.
- **Scoring.** `evaluation/runner.py`:
  - `ScenarioOutcome`: status correct / incorrect / abstained / error;
  - `classify_remediation_target` (evaluator v2);
  - `label_outcome`.
- **Aggregation.** `evaluation/report.py::aggregate`:
  - accuracy with Wilson CI;
  - coverage and accuracy-when-answered;
  - healthy false positives;
  - ECE / Brier;
  - known / unseen;
  - unsafe remediations and premise errors;
  - calls, tokens, cost, p50/p95.
- **Live runner.** `evaluation/live_batch.py`: a ledger budget, resume without
  re-billing, operational failures kept.
- **Component evaluations.** `phase15_eval`, `routing_eval`, `retrieval_eval`,
  `mcp_eval`. Each has `--check`.

## Metric definitions (formulas)

- Accuracy (correct service **and** fault) = correct / cases, with a 95% Wilson CI.
- Coverage = answered / fault cases. Accuracy-when-answered = correct / answered.
- **Accuracy among completed** = correct / cases that finished.
- **End-to-end success** = correct / **all attempted** cases (an operational
  failure counts as a failure).
- **First-attempt end-to-end** = correct, on cases whose first run had no
  operational failure, / attempted.
- Unsafe remediation = an action on the `wrong_service` or on a `healthy` system.

## Real numbers per track (never mixed)

| Track | What it measures | Result |
|---|---|---|
| Deterministic (`make eval-check`) | the gate, router, retriever and MCP; reproducible to the digit | gate: true claims 40/40; routing 72.2% dev / 74.1% held-out; retriever ceiling P@1 1.0; MCP 216/216 identical |
| Retrospective replay | the gate applied to **frozen historical** live outputs | V4 healthy FP 4/4 → 0/4 (not a new run) |
| Live pilot (n=10) | v4e vs v5e parity | 10/10 vs 9/9: **not conclusive** |
| **Live dev batch** (1 run, 54 cases) | router_e vs v4e | router_e 88.9% [77.8, 94.8], e2e 88.9%; v4e 79.6% [67.1, 88.2], first-attempt e2e 75.9%, 6/60 runs failed operationally |
| Held-out live | – | **not run** (needs approval; held out on purpose) |

## Real ledger (`benchmarks/dev_live/ledger.json`)

`attempts: 271 / 300 approved, failed_attempts: 8, cases_started: 114`.

- Retries are disabled (`MAX_RETRIES=0`), so every provider attempt is visible
  and counted.
- The worst case per case (v4e 6, router_e 7) is reserved before a case starts.
- The run stops after 2 consecutive provider errors.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | external; none trained | Learned: not applicable |
| Splits | 54 dev / 54 held-out, 9 families | Evaluation design (fixed) |
| Wilson z | 1.96 | Evaluation setting |
| `OPSPILOT_LLM__MAX_RETRIES` for live batches | 0 (enforced) | Inference/API configuration |
| `requests_per_minute` | 10 in the batch | Inference/API configuration |
| Budget | 300 attempts | Operational configuration (approval) |
| CI regression thresholds | exact reproduction; missed escalations ≤2 / ≤1 | Evaluation thresholds |

## Design decisions

- **Two denominators** (completed vs attempted). Dropping 503s would flatter v4e
  (82.0% → 79.6% after retries; 75.9% first-attempt).
- **A held-out set that is never tuned on.** Thresholds and rules were fixed
  before evaluation, and held-out was evaluated once.
- **No LLM judge for correctness:** the ground truth is structured
  (service and fault). A judge is used only where the truth is free text, and
  it isn't used in these results.

## Limitations

- One live run: LLM nondeterminism is not averaged out. Repeats are needed for
  significance.
- The two architectures ran in different time windows, so provider load
  confounds their operational-failure rates.
- Synthetic scenarios from one 3-service topology.

## Interview Q&A

- **Why isn't 88.9% vs 79.6% a win?** The 95% CIs overlap. The defensible claim
  is "router_e matched v4e at about 30% of the LLM calls on dev, in one run".
- **How do you stop tuning leaking into the held-out?** Frozen hashes, rules
  fixed first, the held-out set evaluated once, and CI enforcing reproduction.
