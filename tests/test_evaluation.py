"""Tests for scenario loading and diagnosis scoring."""

from __future__ import annotations

from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.evaluation.scenarios import load_scenario, load_scenarios
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis


def test_load_scenarios_from_repo() -> None:
    scenarios = load_scenarios()
    ids = {s.id for s in scenarios}
    assert {"payment-latency-cascade", "order-error-spike"} <= ids
    # Held-out scenarios live in a subdir and are NOT in the core suite.
    assert not any(s.id.startswith("ho-") for s in scenarios)


def test_held_out_suite_loads_and_is_leak_free() -> None:
    from opspilot_ai.evaluation.scenarios import HELD_OUT_SCENARIOS_DIR

    held = load_scenarios(HELD_OUT_SCENARIOS_DIR)
    assert held  # at least one signature scenario
    for s in held:
        desc = s.symptom_description().lower()
        assert s.expected_root_cause.service not in desc
        assert s.expected_root_cause.fault_type not in desc


def test_load_single_scenario_ground_truth() -> None:
    s = load_scenario("payment-latency-cascade")
    assert s.expected_root_cause.service == "payment-service"
    assert s.expected_root_cause.fault_type == "latency"
    assert s.drive.target == "api-gateway"


def test_score_fully_correct() -> None:
    s = load_scenario("order-error-spike")
    diag = Diagnosis(
        incident_id=s.id,
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(service="order-service", fault_type="error", confidence=0.9, rationale="x")
        ],
    )
    outcome = score_diagnosis(s, diag)
    assert outcome.correct
    assert outcome.service_correct and outcome.fault_correct
    assert outcome.service_in_topk


def test_score_wrong_service() -> None:
    s = load_scenario("order-error-spike")
    diag = Diagnosis(
        incident_id=s.id,
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(service="payment-service", fault_type="error", confidence=0.5, rationale="x")
        ],
    )
    outcome = score_diagnosis(s, diag)
    assert not outcome.correct
    assert not outcome.service_correct
    assert not outcome.service_in_topk


def test_score_empty_diagnosis() -> None:
    s = load_scenario("payment-latency-cascade")
    diag = Diagnosis(incident_id=s.id, architecture="v1_deterministic")
    outcome = score_diagnosis(s, diag)
    assert outcome.predicted_service is None
    assert not outcome.correct
    assert outcome.status.value == "abstained"


def test_symptom_description_does_not_leak_root_cause() -> None:
    # P1-9: the text handed to an architecture must not name the root-cause
    # service or fault type (those live in the id/title/explanation only).
    for s in load_scenarios():
        desc = s.symptom_description().lower()
        assert s.expected_root_cause.service not in desc
        assert s.expected_root_cause.fault_type not in desc


def test_multi_cause_recall_counts_all_expected() -> None:
    # P1-12: the multi-fault scenario has two expected causes; a diagnosis that
    # names both scores full recall, one scores half.
    s = load_scenario("multi-fault-order-masks-payment")
    assert len(s.all_expected_root_causes()) == 2

    both = Diagnosis(
        incident_id=s.id,
        architecture="x",
        hypotheses=[
            Hypothesis(service="order-service", fault_type="error", confidence=0.9, rationale="x"),
            Hypothesis(
                service="payment-service", fault_type="latency", confidence=0.6, rationale="y"
            ),
        ],
    )
    assert score_diagnosis(s, both).multi_cause_recall == 1.0

    one = Diagnosis(
        incident_id=s.id,
        architecture="x",
        hypotheses=[
            Hypothesis(service="order-service", fault_type="error", confidence=0.9, rationale="x")
        ],
    )
    assert score_diagnosis(s, one).multi_cause_recall == 0.5
