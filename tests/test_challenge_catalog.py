"""Invariants for the held-out challenge suite (offline, no network).

These lock in the two properties that make the suite a *fair* held-out test:
every case is solvable in principle (ground truth is a classifiable fault), and
the ``novel-signature`` family genuinely falls outside the fixed signature table
(so it tests reasoning, not lookup) — without the baseline being modified.
"""

from __future__ import annotations

from opspilot_ai.evaluation.challenge_catalog import build_challenge_suite
from opspilot_ai.tools.signatures import classify_logs

_CLASSIFIABLE = {"latency", "error", "cpu", "memory", "crash"}
_FAMILIES = {"novel-signature", "conflicting-evidence", "incomplete-telemetry", "multi-cause"}


def test_suite_has_all_four_families() -> None:
    cases = build_challenge_suite()
    assert {c.incident_class for c in cases} == _FAMILIES
    # Each family is represented by multiple cases.
    for family in _FAMILIES:
        assert sum(1 for c in cases if c.incident_class == family) >= 3


def test_case_ids_are_unique() -> None:
    cases = build_challenge_suite()
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))


def test_ground_truth_faults_are_classifiable() -> None:
    # Every expected fault (primary + secondary) must be one the architectures can
    # actually produce — otherwise the case would be unscorable by construction.
    for case in build_challenge_suite():
        for rc in case.all_expected_root_causes():
            assert rc.fault_type in _CLASSIFIABLE
            assert rc.service in case.signals


def test_novel_signature_logs_defeat_the_fixed_signature_table() -> None:
    # The whole point of the novel-signature family: the root service's logs
    # describe the fault with wording ABSENT from tools/signatures.py, so the
    # deterministic log classifier cannot recover it. If this ever starts
    # matching, the family has stopped testing reasoning-beyond-lookup.
    for case in build_challenge_suite():
        if case.incident_class != "novel-signature":
            continue
        root = case.expected_root_cause.service
        root_logs = case.signals[root].logs
        assert root_logs, f"{case.id}: novel-signature root should have logs"
        assert classify_logs(root_logs) is None, (
            f"{case.id}: root logs unexpectedly matched the fixed signature table "
            f"-> {classify_logs(root_logs)}"
        )


def test_multi_cause_cases_have_two_independent_roots() -> None:
    for case in build_challenge_suite():
        if case.incident_class != "multi-cause":
            continue
        roots = case.all_expected_root_causes()
        assert len(roots) == 2
        # Two DISTINCT services (independent incidents, not a single cascade).
        assert len({rc.service for rc in roots}) == 2
