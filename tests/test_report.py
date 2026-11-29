"""Tests for benchmark aggregation across repeated runs."""

from __future__ import annotations

from opspilot_ai.evaluation.report import BenchmarkReport, aggregate, render_markdown
from opspilot_ai.evaluation.runner import OutcomeStatus, ScenarioOutcome, error_outcome
from opspilot_ai.evaluation.scenarios import DriveSpec, RootCause, Scenario


def _outcome(scenario: str, correct: bool, latency_s: float, cost: float = 0.0) -> ScenarioOutcome:
    return ScenarioOutcome(
        scenario_id=scenario,
        architecture="v1",
        status=OutcomeStatus.CORRECT if correct else OutcomeStatus.INCORRECT,
        expected_service="payment-service",
        expected_fault="latency",
        predicted_service="payment-service" if correct else "api-gateway",
        predicted_fault="latency",
        diagnosis_validated=correct,
        service_correct=correct,
        fault_correct=True,
        service_in_topk=correct,
        multi_cause_precision=1.0 if correct else 0.0,
        multi_cause_recall=1.0 if correct else 0.0,
        multi_cause_f1=1.0 if correct else 0.0,
        latency_s=latency_s,
        tool_calls=3,
        llm_calls=0,
        tokens=0,
        cost_usd=cost,
    )


def _scenario() -> Scenario:
    return Scenario(
        id="s",
        drive=DriveSpec(target="api-gateway", path="/checkout"),
        expected_root_cause=RootCause(service="payment-service", fault_type="latency"),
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


def test_failures_excluded_from_accuracy() -> None:
    # P1-10: a provider error and an infra error must NOT be counted as wrong
    # answers; accuracy is measured over attempted cells only.
    scenario = _scenario()
    outcomes = [
        _outcome("A", True, 0.05),
        error_outcome(scenario, "v1", OutcomeStatus.PROVIDER_ERROR),
        error_outcome(scenario, "v1", OutcomeStatus.INFRA_ERROR),
    ]
    summary = aggregate("v1", outcomes, repeats=1)
    assert summary.runs == 3
    assert summary.attempted == 1
    assert summary.accuracy == 1.0  # 1/1 attempted, not 1/3
    assert summary.status_counts["provider_error"] == 1
    assert summary.status_counts["infra_error"] == 1


def test_empty_summary_has_attempted_field() -> None:
    summary = aggregate("v1", [], repeats=1)
    assert summary.attempted == 0
    assert summary.accuracy == 0.0


def test_raw_vs_validated_accuracy_reported_separately() -> None:
    # P11-6: a correct-but-UNVALIDATED cell counts toward raw accuracy but not
    # validated accuracy. Here 2 correct attempts, only 1 validated+correct.
    validated_correct = _outcome("A", True, 0.05)  # diagnosis_validated=True (correct=True)
    unvalidated_correct = _outcome("B", True, 0.05)
    unvalidated_correct.diagnosis_validated = False
    summary = aggregate("v4", [validated_correct, unvalidated_correct], repeats=1)
    assert summary.accuracy == 1.0  # raw: 2/2 attempted correct
    assert summary.validated_count == 1
    assert summary.validated_accuracy == 1.0  # 1/1 validated correct


def test_failed_metrics_reported_separately() -> None:
    # P11-12: completion rate + failed-call latency/partial tokens are separate.
    scenario = _scenario()
    ok = _outcome("A", True, 0.05)
    failed = error_outcome(scenario, "v2", OutcomeStatus.PROVIDER_ERROR, latency_s=2.0, tokens=130)
    summary = aggregate("v2", [ok, failed], repeats=1)
    assert summary.completion_rate == 0.5
    assert summary.failed_mean_latency_ms == 2000.0
    assert summary.failed_partial_tokens == 130
    assert summary.failed_tokens_unavailable == 0


def test_failed_token_usage_unavailable_is_not_zero() -> None:
    # P12-7: a cell that failed before any observable usage must NOT contribute a
    # measured-zero to partial tokens; it is counted as unavailable, and its
    # observable wall-clock latency is still recorded.
    scenario = _scenario()
    ok = _outcome("A", True, 0.05)
    failed = error_outcome(scenario, "v2", OutcomeStatus.PROVIDER_ERROR, latency_s=1.5)
    assert failed.instrumentation_complete is False
    assert failed.latency_s == 1.5
    summary = aggregate("v2", [ok, failed], repeats=1)
    assert summary.failed_partial_tokens == 0  # nothing measured, nothing summed
    assert summary.failed_tokens_unavailable == 1
    assert summary.failed_mean_latency_ms == 1500.0


def test_per_class_accuracy_breakout() -> None:
    # Phase 10: accuracy is reported per incident class, not only pooled.
    easy = _outcome("A", True, 0.05)
    easy.incident_class = "single-clear"
    hard_ok = _outcome("B", True, 0.05)
    hard_ok.incident_class = "cascade"
    hard_bad = _outcome("C", False, 0.05)
    hard_bad.incident_class = "cascade"
    summary = aggregate("v4", [easy, hard_ok, hard_bad], repeats=1)
    assert summary.per_class_accuracy["single-clear"] == 1.0
    assert summary.per_class_accuracy["cascade"] == 0.5


def test_frontend_data_generated_from_report() -> None:
    # P2-16: dashboard numbers derive from the machine-readable report via a
    # repeatable transform — not hand-copied.
    from opspilot_ai.evaluation.frontend import render_data_ts, report_to_rows

    report = BenchmarkReport(
        summaries=[aggregate("router", [_outcome("A", True, 1.225, cost=0.0016)], repeats=1)]
    )
    rows = report_to_rows(report)
    assert rows[0]["id"] == "router"
    assert rows[0]["accuracy"] == 100
    assert rows[0]["latencyMs"] == 1225
    assert rows[0]["cost"] == 0.0016
    assert rows[0]["router"] is True

    ts = render_data_ts(report)
    assert "AUTO-GENERATED" in ts
    assert "ArchRow[]" in ts
    assert '"router"' in ts
