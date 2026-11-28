"""Tests for the Phase 10 parameterized scenario generator."""

from __future__ import annotations

from opspilot_ai.evaluation.generator import generate_scenarios


def test_generates_requested_count_reproducibly() -> None:
    a = generate_scenarios(100, seed=1337)
    b = generate_scenarios(100, seed=1337)
    assert len(a) == 100
    assert [s.id for s in a] == [s.id for s in b]  # deterministic
    assert [s.model_dump() for s in a] == [s.model_dump() for s in b]


def test_ids_are_unique_and_anonymized() -> None:
    scenarios = generate_scenarios(100)
    ids = [s.id for s in scenarios]
    assert len(set(ids)) == 100
    # Anonymized: ids never name a service or fault type.
    for s in scenarios:
        assert s.expected_root_cause.service not in s.id
        assert s.expected_root_cause.fault_type not in s.id


def test_descriptions_do_not_leak_root_cause() -> None:
    for s in generate_scenarios(100):
        desc = s.symptom_description().lower()
        assert s.expected_root_cause.service not in desc
        assert s.expected_root_cause.fault_type not in desc


def test_only_observable_fault_types_generated() -> None:
    # cpu/memory are excluded — the sim telemetry can't distinguish them from latency.
    faults = {s.expected_root_cause.fault_type for s in generate_scenarios(100)}
    assert faults <= {"latency", "error", "crash"}
    assert not ({"cpu", "memory"} & faults)


def test_injected_fault_matches_labeled_root_cause() -> None:
    # Ground truth is correct by construction: the labeled root is actually injected.
    for s in generate_scenarios(100):
        rc = s.expected_root_cause
        injected = {(step.service, step.fault.get("type")) for step in s.inject}
        assert (rc.service, rc.fault_type) in injected


def test_diversity_across_classes_and_services() -> None:
    scenarios = generate_scenarios(100)
    classes = {s.incident_class for s in scenarios}
    services = {s.expected_root_cause.service for s in scenarios}
    assert len(classes) >= 4  # multiple incident classes represented
    assert services == {"order-service", "payment-service"}
