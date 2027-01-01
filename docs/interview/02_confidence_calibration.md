# 2. Confidence calibration. Status: implemented (measurement + caps); no recalibration model

**Problem.** A confidence of 0.8 is only useful if roughly 80% of such answers
are right. The planner acts only above 0.6, and the router accepts a probe only
above 0.7, so confidence quality determines safety and cost.

## Source

- `evaluation/metrics.py`: `expected_calibration_error(conf, correct, bins=10)`
  and `brier_score`.
- `evaluation/report.py::aggregate`: ECE and Brier over **answered** cells, i.e.
  cells with a predicted root cause.
- `evaluation/runner.py`:
  - `ScenarioOutcome.predicted_confidence` is the confidence **after** the gate's
    caps (the value actually used);
  - `model_confidence` is the raw model value, kept for comparison.
- `guardrails/evidence_validation.py::ClaimValidation.confidence_cap()`: 0.5 if
  the fault is uncorroborated, 0.3 if it is contradicted.

## Formulas

- **ECE** = Σ_b (n_b / N) · |acc_b − conf_b| over 10 equal-width bins.
- **Brier** = (1/N) Σ (c_i − y_i)², where y ∈ {0, 1}.

## Real input → intermediate → output (live dev batch, `benchmarks/dev_live/`)

**Input.** One row per answered case: `(predicted_confidence, correct)`. Example:
router_e on `p15-dev-041`, where the probe answered `payment-service/latency`
at 0.73 and it was correct.

**Intermediate.** Reliability bins (5 bins here for readability, from `examples.json`):

| Architecture | Bin | n | Accuracy |
|---|---|---|---|
| router_e | [0.4, 0.6) | 2 | 0.50 |
| router_e | [0.6, 0.8) | 7 | 0.857 |
| router_e | [0.8, 1.0) | 27 | 0.889 |
| v4e | [0.4, 0.6) | 3 | 0.333 |
| v4e | [0.8, 1.0) | 29 | 0.862 |

**Output** (10-bin, from `report.json`): router_e ECE **0.067**, Brier 0.121;
v4e ECE **0.136**, Brier 0.146. The 10-case pilot gave v4e 0.079 / 0.036 and
v5e 0.086 / 0.037 (n=10).

## Internal working

The model states a confidence. The gate then caps it when the evidence does not
corroborate the fault, so a model that is confidently wrong about an
*unsupported* claim is pulled below the action threshold. Calibration is
measured on the capped value, because that is what drives actions.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | external Gemini; none trained | Learned: not applicable |
| Confidence caps | 0.5 / 0.3 | Architecture hyperparameter |
| Router acceptance threshold | 0.7 | Architecture hyperparameter |
| Remediation floor | 0.6 | Architecture hyperparameter |
| ECE bins | 10 | Evaluation setting (fixed) |
| `temperature` | 0.0 | Inference/API configuration |

## Design decisions and alternatives

- **Caps instead of recalibration.** Temperature or isotonic scaling needs a
  calibration set. With n≈30 answered cases per run, a fitted mapping would
  overfit. **Deferred** until there are ≥3 repeats on dev, and it would only
  ever be fitted on dev.
- **Brier reported alongside ECE.** ECE is unstable with few points per bin.
  Brier has no binning.

## Edge cases

- Abstentions have no confidence and are excluded from ECE, but are reported in
  coverage.
- A healthy verdict is not a root-cause prediction, so it isn't in the bins.

## Evaluation and limitations

- Single live run; with n=29–36 answered cases, these ECE values have wide
  uncertainty. **Not a claim of good calibration**, just a measurement.
- Low-confidence bins are less accurate (0.50 and 0.33 at [0.4, 0.6)) than
  high-confidence bins (0.89 and 0.86), so confidence is at least ordered
  correctly. The low bins hold only 2–3 cases each.

## Interview Q&A

- **Why not ask the LLM for better confidence?** Verbalized confidence is
  known to be poorly calibrated. The deterministic cap is testable and model-agnostic.
- **What would you change with more data?** Fit isotonic regression on dev
  repeats, check ECE on held-out once, and keep the caps as a safety floor.
