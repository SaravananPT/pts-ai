"""Tests for benchmark aggregation across repeated runs."""

from __future__ import annotations

from opspilot_ai.evaluation.report import BenchmarkReport, aggregate, render_markdown
from opspilot_ai.evaluation.runner import ScenarioOutcome


def _outcome(scenario: str, correct: bool, latency_s: float, cost: float = 0.0) -> ScenarioOutcome:
    return ScenarioOutcome(
        scenario_id=scenario,
        architecture="v1",
        expected_service="payment-service",
        expected_fault="latency",
        predicted_service="payment-service" if correct else "api-gateway",
        predicted_fault="latency",
        service_correct=correct,
        fault_correct=True,
        service_in_topk=correct,
        latency_s=latency_s,
        tool_calls=3,
        llm_calls=0,
        tokens=0,
        cost_usd=cost,
    )


def test_aggregate_accuracy_and_latency() -> None:
    # Two scenarios, two repeats: scenario A always correct, B always wrong.
    outcomes = [
        _outcome("A", True, 0.05),
        _outcome("B", False, 0.07),
        _outcome("A", True, 0.05),
        _outcome("B", False, 0.07),
    ]
    summary = aggregate("v1", outcomes, repeats=2)
    assert summary.runs == 4
    assert summary.scenarios == 2
    assert summary.accuracy == 0.5
    assert summary.per_scenario_success == {"A": 1.0, "B": 0.0}
    assert 59 <= summary.mean_latency_ms <= 61  # mean of 50 and 70 ms


def test_aggregate_handles_empty() -> None:
    summary = aggregate("v1", [], repeats=1)
    assert summary.runs == 0
    assert summary.accuracy == 0.0


def test_render_markdown_has_rows() -> None:
    report = BenchmarkReport(summaries=[aggregate("v1", [_outcome("A", True, 0.05)], repeats=1)])
    md = render_markdown(report)
    assert "Architecture" in md
    assert "v1" in md
