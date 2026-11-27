"""Aggregate scenario outcomes into per-architecture summaries.

LLM architectures are nondeterministic, so cells are run N times and summarized
with mean latency and a per-scenario success rate — a measurement, not an anecdote.
"""

from __future__ import annotations

from statistics import mean, pstdev

from pydantic import BaseModel, Field

from opspilot_ai.evaluation.runner import ScenarioOutcome


class ArchitectureSummary(BaseModel):
    architecture: str
    runs: int
    scenarios: int
    accuracy: float = Field(description="Fraction of runs with correct service AND fault.")
    service_accuracy: float
    topk_accuracy: float
    mean_latency_ms: float
    stdev_latency_ms: float
    total_cost_usd: float
    mean_tool_calls: float
    mean_llm_calls: float
    per_scenario_success: dict[str, float] = Field(default_factory=dict)


class BenchmarkReport(BaseModel):
    summaries: list[ArchitectureSummary] = Field(default_factory=list)


def aggregate(
    architecture: str, outcomes: list[ScenarioOutcome], *, repeats: int
) -> ArchitectureSummary:
    if not outcomes:
        return ArchitectureSummary(
            architecture=architecture,
            runs=0,
            scenarios=0,
            accuracy=0.0,
            service_accuracy=0.0,
            topk_accuracy=0.0,
            mean_latency_ms=0.0,
            stdev_latency_ms=0.0,
            total_cost_usd=0.0,
            mean_tool_calls=0.0,
            mean_llm_calls=0.0,
        )
    n = len(outcomes)
    latencies_ms = [o.latency_s * 1000 for o in outcomes]

    per_scenario: dict[str, list[int]] = {}
    for o in outcomes:
        per_scenario.setdefault(o.scenario_id, []).append(1 if o.correct else 0)

    return ArchitectureSummary(
        architecture=architecture,
        runs=n,
        scenarios=len(per_scenario),
        accuracy=sum(o.correct for o in outcomes) / n,
        service_accuracy=sum(o.service_correct for o in outcomes) / n,
        topk_accuracy=sum(o.service_in_topk for o in outcomes) / n,
        mean_latency_ms=mean(latencies_ms),
        stdev_latency_ms=pstdev(latencies_ms) if n > 1 else 0.0,
        total_cost_usd=sum(o.cost_usd for o in outcomes),
        mean_tool_calls=mean(o.tool_calls for o in outcomes),
        mean_llm_calls=mean(o.llm_calls for o in outcomes),
        per_scenario_success={k: mean(v) for k, v in per_scenario.items()},
    )


def render_markdown(report: BenchmarkReport) -> str:
    lines = [
        "| Architecture | Accuracy | Svc acc | Mean latency | Cost | LLM calls |",
        "|---|---|---|---|---|---|",
    ]
    for s in report.summaries:
        lines.append(
            f"| {s.architecture} | {s.accuracy:.0%} | {s.service_accuracy:.0%} | "
            f"{s.mean_latency_ms:.0f}±{s.stdev_latency_ms:.0f} ms | "
            f"${s.total_cost_usd:.4f} | {s.mean_llm_calls:.1f} |"
        )
    return "\n".join(lines)
