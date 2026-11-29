"""Aggregate scenario outcomes into per-architecture summaries.

LLM architectures are nondeterministic, so cells are run N times and summarized
with mean latency and a per-scenario success rate — a measurement, not an anecdote.
"""

from __future__ import annotations

from statistics import mean, pstdev

from pydantic import BaseModel, Field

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
    topk_accuracy: float = 0.0
    # Multi-cause scoring over (service, fault_type) pairs (P11-7).
    multi_cause_precision: float = 0.0
    multi_cause_recall: float = 0.0
    multi_cause_f1: float = 0.0
    mean_latency_ms: float = 0.0
    stdev_latency_ms: float = 0.0
    total_cost_usd: float = 0.0
    mean_tool_calls: float = 0.0
    mean_llm_calls: float = 0.0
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
    for o in attempted:
        per_scenario.setdefault(o.scenario_id, []).append(1 if o.correct else 0)
        per_class.setdefault(o.incident_class, []).append(1 if o.correct else 0)

    # Validated subset (P11-6): accuracy among explicitly-validated diagnoses only.
    validated = [o for o in attempted if o.diagnosis_validated]
    # Failure throughput (P11-12): partial work done by cells that did not succeed.
    failed = [o for o in outcomes if not o.attempted]
    failed_latencies = [o.latency_s * 1000 for o in failed]

    def frac(pred: int, denom: int) -> float:
        return pred / denom if denom else 0.0

    return ArchitectureSummary(
        architecture=architecture,
        runs=n,
        scenarios=len(per_scenario),
        attempted=a,
        accuracy=frac(sum(o.correct for o in attempted), a),
        validated_count=len(validated),
        validated_accuracy=frac(sum(o.correct for o in validated), len(validated)),
        service_accuracy=frac(sum(o.service_correct for o in attempted), a),
        topk_accuracy=frac(sum(o.service_in_topk for o in attempted), a),
        multi_cause_precision=mean(o.multi_cause_precision for o in attempted) if a else 0.0,
        multi_cause_recall=mean(o.multi_cause_recall for o in attempted) if a else 0.0,
        multi_cause_f1=mean(o.multi_cause_f1 for o in attempted) if a else 0.0,
        mean_latency_ms=mean(latencies_ms) if a else 0.0,
        stdev_latency_ms=pstdev(latencies_ms) if a > 1 else 0.0,
        total_cost_usd=sum(o.cost_usd for o in attempted),
        mean_tool_calls=mean(o.tool_calls for o in attempted) if a else 0.0,
        mean_llm_calls=mean(o.llm_calls for o in attempted) if a else 0.0,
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
    return "\n".join(lines)
