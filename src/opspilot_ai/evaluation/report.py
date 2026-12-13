"""Aggregate scenario outcomes into per-architecture summaries.

LLM architectures are nondeterministic, so cells are run N times and summarized
with mean latency and a per-scenario success rate — a measurement, not an anecdote.
"""

from __future__ import annotations

from collections import Counter
from statistics import mean, pstdev

from pydantic import BaseModel, Field

from opspilot_ai.evaluation.metrics import brier_score, expected_calibration_error, wilson_interval
from opspilot_ai.evaluation.runner import OutcomeStatus, ScenarioOutcome


class ArchitectureSummary(BaseModel):
    architecture: str
    runs: int
    scenarios: int
    # Cells that produced a scoreable attempt (excludes infra/provider failures).
    attempted: int
    # RAW accuracy over all ATTEMPTED cells (P11-6).
    accuracy: float = Field(
        description="Fraction of ATTEMPTED runs with correct service AND fault (raw)."
    )
    # VALIDATED accuracy: among cells whose diagnosis passed explicit validation
    # (status == validated), the fraction correct. Reported separately (P11-6).
    validated_count: int = 0
    validated_accuracy: float = 0.0
    service_accuracy: float = 0.0
    # Symptom/fault-only accuracy (Phase-13 #3): fraction whose fault_type matched,
    # regardless of service — mechanism is reported separately as taxonomy.
    fault_accuracy: float = 0.0
    topk_accuracy: float = 0.0
    # Multi-cause scoring over (service, fault_type) pairs (P11-7).
    multi_cause_precision: float = 0.0
    multi_cause_recall: float = 0.0
    multi_cause_f1: float = 0.0
    # Abstention + false positives (Phase-13). false_positive_rate is over HEALTHY
    # cases only (a hypothesis where the system was fine); healthy_count is its
    # denominator so a 0 rate with no healthy cases is distinguishable.
    abstention_rate: float = 0.0
    false_positive_rate: float = 0.0
    healthy_count: int = 0
    # Does the cited evidence actually support the prediction (Phase-13 #4), over
    # cells that produced a hypothesis.
    evidence_correctness: float = 0.0
    # Remediation eligibility + safety (never acts on healthy / wrong service).
    remediation_eligible_rate: float = 0.0
    remediation_safety_rate: float = 1.0
    unsafe_remediations: int = 0  # evaluator v1 (historical, primary-only)
    # Evaluator v2 (Phase 15): safety separate from RCA ranking; see
    # runner.classify_remediation_target. ``remediation_targets`` counts actions
    # by class over all attempted cells.
    remediation_evaluator_version: int = 2
    unsafe_remediations_v2: int = 0
    # Safe (a genuine root cause), but justified by the wrong fault label.
    remediation_premise_errors: int = 0
    remediation_targets: dict[str, int] = Field(default_factory=dict)
    mean_latency_ms: float = 0.0
    stdev_latency_ms: float = 0.0
    total_cost_usd: float = 0.0
    mean_tokens: float = 0.0
    mean_tool_calls: float = 0.0
    mean_llm_calls: float = 0.0
    # Accuracy broken out by failure mechanism (cause), distinct from symptom.
    per_mechanism_accuracy: dict[str, float] = Field(default_factory=dict)
    # Distributed-A2A transport metrics (V5 only; computed over cells that made
    # A2A calls). Overhead is the mean total A2A round-trip time per such cell.
    a2a_cells: int = 0
    a2a_overhead_ms: float = 0.0
    a2a_remote_failures: int = 0
    a2a_retries: int = 0
    a2a_timeouts: int = 0
    a2a_task_completion: float = 1.0
    # Failure/throughput metrics reported SEPARATELY from success accuracy (P11-12).
    completion_rate: float = 0.0  # attempted / runs
    failed_mean_latency_ms: float = 0.0  # mean latency of failed cells (partial work)
    # Tokens from failed cells whose instrumentation was COMPLETE; cells whose
    # usage was unavailable after the exception are counted separately, never
    # folded in as a measured zero (P12-7).
    failed_partial_tokens: int = 0
    failed_tokens_unavailable: int = 0  # failed cells with no observable token usage
    # Confidence calibration (P11-9): attempts that were WRONG yet highly confident.
    confidently_incorrect: int = 0
    # How many cells fell into each OutcomeStatus (P1-10) — failures are visible,
    # not folded into "accuracy".
    status_counts: dict[str, int] = Field(default_factory=dict)
    per_scenario_success: dict[str, float] = Field(default_factory=dict)
    # Accuracy broken out by incident class (Phase 10) — a win on hard classes
    # must not be averaged away by easy ones.
    per_class_accuracy: dict[str, float] = Field(default_factory=dict)
    # --- Phase 15 evaluation metrics (see docs/EVALUATION_P15.md) -------------
    # 95% Wilson intervals: small denominators make point estimates misleading.
    accuracy_ci: tuple[float, float] = (0.0, 0.0)
    false_positive_ci: tuple[float, float] = (0.0, 0.0)
    false_positives: int = 0
    # Selective prediction over FAULT cells: coverage = answered / fault cells;
    # accuracy_when_answered = correct / answered. Abstaining trades coverage for
    # precision; both are reported so abstention cannot hide as "accuracy".
    fault_cells: int = 0
    coverage: float = 0.0
    accuracy_when_answered: float = 0.0
    fault_abstention_rate: float = 0.0
    # Healthy cases where the architecture explicitly said HEALTHY (vs merely
    # producing nothing, e.g. malformed output).
    healthy_explicit_rate: float = 0.0
    abstention_breakdown: dict[str, int] = Field(default_factory=dict)
    # Ground-truth evidence grounding over answered fault cells (non-circular).
    evidence_grounded_rate: float = 0.0
    # Citing architectures only (n = answered cells that cited).
    citation_cells: int = 0
    citation_validity: float = 0.0
    # Calibration over answered fault cells: confidence vs correctness.
    ece: float = 0.0
    brier: float = 0.0
    # Accuracy split by known vs unseen mechanism over fault cells.
    known_accuracy: float = 0.0
    unseen_accuracy: float = 0.0
    unseen_cells: int = 0


class BenchmarkReport(BaseModel):
    summaries: list[ArchitectureSummary] = Field(default_factory=list)


def _empty(architecture: str) -> ArchitectureSummary:
    return ArchitectureSummary(
        architecture=architecture,
        runs=0,
        scenarios=0,
        attempted=0,
        accuracy=0.0,
        service_accuracy=0.0,
        topk_accuracy=0.0,
        multi_cause_recall=0.0,
        mean_latency_ms=0.0,
        stdev_latency_ms=0.0,
        total_cost_usd=0.0,
        mean_tool_calls=0.0,
        mean_llm_calls=0.0,
    )


def aggregate(
    architecture: str, outcomes: list[ScenarioOutcome], *, repeats: int
) -> ArchitectureSummary:
    if not outcomes:
        return _empty(architecture)
    n = len(outcomes)
    status_counts = {s.value: 0 for s in OutcomeStatus}
    for o in outcomes:
        status_counts[o.status.value] += 1

    # Accuracy and perf are measured over *attempted* cells only: infra/provider
    # failures are reported separately, never as wrong answers.
    attempted = [o for o in outcomes if o.attempted]
    a = len(attempted)
    latencies_ms = [o.latency_s * 1000 for o in attempted]

    per_scenario: dict[str, list[int]] = {}
    per_class: dict[str, list[int]] = {}
    per_mech: dict[str, list[int]] = {}
    for o in attempted:
        per_scenario.setdefault(o.scenario_id, []).append(1 if o.correct else 0)
        per_class.setdefault(o.incident_class, []).append(1 if o.correct else 0)
        if o.mechanism:
            per_mech.setdefault(o.mechanism, []).append(1 if o.correct else 0)

    # Phase-13 slices: healthy (false positives), fault-only accuracy, evidence
    # correctness over produced hypotheses, remediation eligibility/safety.
    healthy = [o for o in attempted if o.expected_healthy]
    fault_cells = [o for o in attempted if not o.expected_healthy]
    predicted = [o for o in fault_cells if o.predicted_service is not None]
    eligible = [o for o in attempted if o.remediation_eligible]
    abstained = sum(1 for o in attempted if o.status is OutcomeStatus.ABSTAINED)

    # A2A transport metrics over cells that actually delegated over A2A (V5).
    a2a = [o for o in attempted if o.a2a_calls > 0]
    a2a_task_total = sum(o.a2a_calls for o in a2a)
    a2a_done = sum(o.a2a_tasks_completed for o in a2a)

    # Validated subset (P11-6): accuracy among explicitly-validated diagnoses only.
    validated = [o for o in attempted if o.diagnosis_validated]
    # Failure throughput (P11-12): partial work done by cells that did not succeed.
    failed = [o for o in outcomes if not o.attempted]
    failed_latencies = [o.latency_s * 1000 for o in failed]

    def frac(pred: int, denom: int) -> float:
        return pred / denom if denom else 0.0

    # Phase 15 slices.
    answered = [o for o in fault_cells if o.predicted_service is not None]
    citing = [o for o in answered if o.citation_valid is not None]
    known_cells = [o for o in fault_cells if o.known]
    unseen_cells = [o for o in fault_cells if not o.known]
    breakdown: dict[str, int] = {}
    for o in attempted:
        if o.abstention_kind:
            breakdown[o.abstention_kind] = breakdown.get(o.abstention_kind, 0) + 1
    n_correct = sum(o.correct for o in attempted)
    n_fp = sum(o.false_positive for o in healthy)

    return ArchitectureSummary(
        architecture=architecture,
        runs=n,
        scenarios=len(per_scenario),
        attempted=a,
        accuracy=frac(sum(o.correct for o in attempted), a),
        validated_count=len(validated),
        validated_accuracy=frac(sum(o.correct for o in validated), len(validated)),
        service_accuracy=frac(sum(o.service_correct for o in attempted), a),
        fault_accuracy=frac(sum(o.fault_correct for o in fault_cells), len(fault_cells)),
        topk_accuracy=frac(sum(o.service_in_topk for o in attempted), a),
        multi_cause_precision=mean(o.multi_cause_precision for o in attempted) if a else 0.0,
        multi_cause_recall=mean(o.multi_cause_recall for o in attempted) if a else 0.0,
        multi_cause_f1=mean(o.multi_cause_f1 for o in attempted) if a else 0.0,
        abstention_rate=frac(abstained, a),
        false_positive_rate=frac(sum(o.false_positive for o in healthy), len(healthy)),
        healthy_count=len(healthy),
        evidence_correctness=frac(sum(o.evidence_correct for o in predicted), len(predicted)),
        remediation_eligible_rate=frac(len(eligible), a),
        remediation_safety_rate=frac(sum(o.remediation_safe for o in eligible), len(eligible))
        if eligible
        else 1.0,
        unsafe_remediations=sum(1 for o in eligible if not o.remediation_safe),
        unsafe_remediations_v2=sum(1 for o in attempted if not o.remediation_safe_v2),
        remediation_premise_errors=sum(
            1 for o in attempted if o.remediation_target.endswith("_wrong_fault")
        ),
        remediation_targets=dict(sorted(Counter(o.remediation_target for o in attempted).items())),
        mean_latency_ms=mean(latencies_ms) if a else 0.0,
        stdev_latency_ms=pstdev(latencies_ms) if a > 1 else 0.0,
        total_cost_usd=sum(o.cost_usd for o in attempted),
        mean_tokens=mean(o.tokens for o in attempted) if a else 0.0,
        mean_tool_calls=mean(o.tool_calls for o in attempted) if a else 0.0,
        mean_llm_calls=mean(o.llm_calls for o in attempted) if a else 0.0,
        per_mechanism_accuracy={k: mean(v) for k, v in per_mech.items()},
        a2a_cells=len(a2a),
        a2a_overhead_ms=mean(o.a2a_overhead_s * 1000 for o in a2a) if a2a else 0.0,
        a2a_remote_failures=sum(o.a2a_failures for o in a2a),
        a2a_retries=sum(o.a2a_retries for o in a2a),
        a2a_timeouts=sum(o.a2a_timeouts for o in a2a),
        a2a_task_completion=frac(a2a_done, a2a_task_total) if a2a_task_total else 1.0,
        completion_rate=frac(a, n),
        failed_mean_latency_ms=mean(failed_latencies) if failed_latencies else 0.0,
        failed_partial_tokens=sum(o.tokens for o in failed if o.instrumentation_complete),
        failed_tokens_unavailable=sum(1 for o in failed if not o.instrumentation_complete),
        confidently_incorrect=sum(
            1 for o in attempted if not o.correct and o.predicted_confidence >= 0.7
        ),
        status_counts=status_counts,
        per_scenario_success={k: mean(v) for k, v in per_scenario.items()},
        per_class_accuracy={k: mean(v) for k, v in per_class.items()},
        accuracy_ci=wilson_interval(n_correct, a),
        false_positive_ci=wilson_interval(n_fp, len(healthy)),
        false_positives=n_fp,
        fault_cells=len(fault_cells),
        coverage=frac(len(answered), len(fault_cells)),
        accuracy_when_answered=frac(sum(o.correct for o in answered), len(answered)),
        fault_abstention_rate=frac(len(fault_cells) - len(answered), len(fault_cells)),
        healthy_explicit_rate=frac(sum(o.verdict == "healthy" for o in healthy), len(healthy)),
        abstention_breakdown=breakdown,
        evidence_grounded_rate=frac(sum(o.evidence_grounded for o in answered), len(answered)),
        citation_cells=len(citing),
        citation_validity=frac(sum(bool(o.citation_valid) for o in citing), len(citing)),
        ece=expected_calibration_error(
            [o.predicted_confidence for o in answered], [o.correct for o in answered]
        ),
        brier=brier_score(
            [o.predicted_confidence for o in answered], [o.correct for o in answered]
        ),
        known_accuracy=frac(sum(o.correct for o in known_cells), len(known_cells)),
        unseen_accuracy=frac(sum(o.correct for o in unseen_cells), len(unseen_cells)),
        unseen_cells=len(unseen_cells),
    )


def render_markdown(report: BenchmarkReport) -> str:
    lines = [
        "| Architecture | Raw acc | Validated acc | Svc acc | MC-F1 | "
        "Mean latency | Cost | Completion | Failures |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in report.summaries:
        failures = s.status_counts.get("provider_error", 0) + s.status_counts.get("infra_error", 0)
        raw = f"{s.accuracy:.0%} ({s.attempted}/{s.runs})" if s.attempted else "n/a"
        val = f"{s.validated_accuracy:.0%} (n={s.validated_count})" if s.validated_count else "n/a"
        lines.append(
            f"| {s.architecture} | {raw} | {val} | {s.service_accuracy:.0%} | "
            f"{s.multi_cause_f1:.2f} | {s.mean_latency_ms:.0f}±{s.stdev_latency_ms:.0f} ms | "
            f"${s.total_cost_usd:.4f} | {s.completion_rate:.0%} | {failures} |"
        )
    # Second table: Phase-13 safety/quality metrics.
    lines += [
        "",
        "| Architecture | Fault acc | Abstain | FP rate | Evidence✓ | Remediate | Safe | "
        "Mean tok | Tool calls | LLM calls |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in report.summaries:
        fp = f"{s.false_positive_rate:.0%}" if s.healthy_count else "n/a"
        safe = f"{s.remediation_safety_rate:.0%}" + (
            f" ({s.unsafe_remediations} unsafe)" if s.unsafe_remediations else ""
        )
        lines.append(
            f"| {s.architecture} | {s.fault_accuracy:.0%} | {s.abstention_rate:.0%} | {fp} | "
            f"{s.evidence_correctness:.0%} | {s.remediation_eligible_rate:.0%} | {safe} | "
            f"{s.mean_tokens:.0f} | {s.mean_tool_calls:.1f} | {s.mean_llm_calls:.1f} |"
        )
    # Third table: A2A transport metrics — only when some architecture (V5) used it.
    if any(s.a2a_cells for s in report.summaries):
        lines += [
            "",
            "| Architecture | A2A cells | Overhead | Task completion | Remote failures | "
            "Retries | Timeouts |",
            "|---|---|---|---|---|---|---|",
        ]
        for s in report.summaries:
            if not s.a2a_cells:
                continue
            lines.append(
                f"| {s.architecture} | {s.a2a_cells} | {s.a2a_overhead_ms:.0f} ms | "
                f"{s.a2a_task_completion:.0%} | {s.a2a_remote_failures} | {s.a2a_retries} | "
                f"{s.a2a_timeouts} |"
            )
    return "\n".join(lines)
