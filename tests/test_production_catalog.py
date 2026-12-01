"""Invariants for the behavioural production catalogue (offline, no network)."""

from __future__ import annotations

from opspilot_ai.evaluation.failure_model import all_mechanisms
from opspilot_ai.evaluation.production_catalog import build_production_suite

_CLASSIFIABLE = {"latency", "error", "cpu", "memory", "crash"}


def test_ids_unique_and_tagged() -> None:
    cases = build_production_suite()
    assert len({c.id for c in cases}) == len(cases)
    assert all(c.category == "production" for c in cases)


def test_covers_every_mechanism_and_composite_classes() -> None:
    cases = build_production_suite()
    mechs_seen = {c.mechanism for c in cases}
    for m in all_mechanisms():
        assert m.mechanism in mechs_seen, f"{m.mechanism} missing from production suite"
    classes = {c.incident_class for c in cases}
    assert {"multi-cause", "conflicting-evidence", "healthy"} <= classes


def test_known_flag_matches_mechanism() -> None:
    held = {m.mechanism for m in all_mechanisms() if m.held_out}
    for c in build_production_suite():
        if c.mechanism in held and "+" not in c.mechanism:
            assert not c.known, f"{c.id} should be flagged unseen"


def test_single_mechanism_symptom_matches_mechanism() -> None:
    mech_by_name = {m.mechanism: m for m in all_mechanisms()}
    for c in build_production_suite():
        if c.mechanism in mech_by_name and c.incident_class not in ("multi-cause",):
            assert c.expected_root_cause.fault_type == mech_by_name[c.mechanism].symptom


def test_multi_cause_has_two_distinct_roots() -> None:
    for c in build_production_suite():
        if c.incident_class != "multi-cause":
            continue
        roots = c.all_expected_root_causes()
        assert len(roots) == 2
        assert len({r.service for r in roots}) == 2


def test_healthy_cases_are_no_fault() -> None:
    healthy = [c for c in build_production_suite() if c.incident_class == "healthy"]
    assert healthy
    for c in healthy:
        assert c.expected_healthy
        assert c.expected_root_cause.fault_type == "none"


def test_no_answer_leakage_in_symptom_text() -> None:
    # The description handed to the architecture must carry NO per-case information:
    # all non-healthy cases share one generic symptom string, all healthy share
    # another, and neither names the root service or the fault type (Phase-13 #5).
    cases = build_production_suite()
    non_healthy = {c.symptom_description() for c in cases if not c.expected_healthy}
    healthy = {c.symptom_description() for c in cases if c.expected_healthy}
    assert len(non_healthy) == 1  # identical, case-independent -> nothing to leak
    assert len(healthy) == 1
    for c in cases:
        text = c.symptom_description().lower()
        assert c.expected_root_cause.service not in ("order-service", "payment-service") or (
            c.expected_root_cause.service not in text
        )
        for fault in _CLASSIFIABLE:
            assert fault not in text.split()


def test_suite_is_reproducible() -> None:
    a = [c.model_dump() for c in build_production_suite()]
    b = [c.model_dump() for c in build_production_suite()]
    assert a == b
