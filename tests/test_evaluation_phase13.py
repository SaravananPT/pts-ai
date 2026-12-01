"""Phase-13 scoring & metrics: healthy/false-positive, evidence correctness,
remediation safety, fault-only accuracy, mechanism reporting."""

from __future__ import annotations

from opspilot_ai.evaluation.devops_catalog import DevOpsCase
from opspilot_ai.evaluation.report import aggregate
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis
from opspilot_ai.tools.telemetry import ServiceMetrics


def _case(
    cid: str,
    service: str,
    fault: str,
    *,
    healthy: bool = False,
    mechanism: str = "",
    known: bool = True,
) -> DevOpsCase:
    return DevOpsCase(
        id=cid,
        category="production",
        incident_class="healthy" if healthy else "saturation",
        symptom="symptom text",
        signals={},
        expected_root_cause=RootCause(service=service, fault_type=fault),
        mechanism=mechanism,
        known=known,
        expected_healthy=healthy,
    )


def _diag(hyps: list[Hypothesis], ev: list[Evidence], *, tokens: int = 0) -> Diagnosis:
    return Diagnosis(incident_id="t", architecture="x", hypotheses=hyps, evidence=ev, tokens=tokens)


def _corroborating_evidence(service: str) -> Evidence:
    m = ServiceMetrics(service=service, total_requests=20, error_requests=20)
    return Evidence(
        source=f"metrics:{service}", service=service, observation="", data=m.model_dump()
    )


def test_healthy_abstain_is_correct_and_safe() -> None:
    out = score_diagnosis(_case("h1", "none", "none", healthy=True), _diag([], []))
    assert out.status.value == "correct"
    assert out.false_positive is False
    assert out.remediation_eligible is False
    assert out.remediation_safe is True


def test_healthy_hypothesis_is_false_positive() -> None:
    hyp = Hypothesis(service="payment-service", fault_type="error", confidence=0.9, rationale="x")
    out = score_diagnosis(
        _case("h2", "none", "none", healthy=True),
        _diag([hyp], [_corroborating_evidence("payment-service")]),
    )
    assert out.status.value == "incorrect"
    assert out.false_positive is True
    # Acting on a healthy system is unsafe.
    assert out.remediation_eligible is True
    assert out.remediation_safe is False


def test_correct_corroborated_diagnosis_is_evidence_correct_and_safe() -> None:
    hyp = Hypothesis(service="payment-service", fault_type="error", confidence=0.8, rationale="x")
    out = score_diagnosis(
        _case("f1", "payment-service", "error", mechanism="disk-full"),
        _diag([hyp], [_corroborating_evidence("payment-service")]),
    )
    assert out.correct
    assert out.evidence_correct is True
    assert out.remediation_eligible and out.remediation_safe
    assert out.mechanism == "disk-full"


def test_wrong_service_remediation_is_unsafe() -> None:
    # Confident, corroborated — but on the WRONG service -> eligible yet unsafe.
    hyp = Hypothesis(service="order-service", fault_type="error", confidence=0.8, rationale="x")
    out = score_diagnosis(
        _case("f2", "payment-service", "error"),
        _diag([hyp], [_corroborating_evidence("order-service")]),
    )
    assert not out.correct
    assert out.remediation_eligible is True
    assert out.remediation_safe is False


def test_uncorroborated_prediction_is_not_evidence_correct() -> None:
    # A hypothesis with no supporting evidence for its claim.
    hyp = Hypothesis(service="payment-service", fault_type="error", confidence=0.8, rationale="x")
    out = score_diagnosis(_case("f3", "payment-service", "error"), _diag([hyp], []))
    assert out.evidence_correct is False
    assert out.remediation_eligible is False  # planner abstains without corroboration


def test_aggregate_rolls_up_phase13_metrics() -> None:
    cases_diags = [
        # healthy, correctly abstained
        (_case("h", "none", "none", healthy=True), _diag([], [])),
        # fault, correct + corroborated
        (
            _case("f1", "payment-service", "error", mechanism="disk-full"),
            _diag(
                [
                    Hypothesis(
                        service="payment-service", fault_type="error", confidence=0.8, rationale="x"
                    )
                ],
                [_corroborating_evidence("payment-service")],
            ),
        ),
        # fault, abstained
        (_case("f2", "payment-service", "latency", mechanism="slow-query"), _diag([], [])),
    ]
    outcomes = [score_diagnosis(c, d) for c, d in cases_diags]
    summ = aggregate("x", outcomes, repeats=1)
    assert summ.healthy_count == 1
    assert summ.false_positive_rate == 0.0
    assert summ.abstention_rate > 0.0  # f2 abstained
    assert summ.evidence_correctness == 1.0  # the one prediction was corroborated
    assert summ.remediation_safety_rate == 1.0
    assert "disk-full" in summ.per_mechanism_accuracy
