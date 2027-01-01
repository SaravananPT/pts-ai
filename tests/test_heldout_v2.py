"""The second held-out suite stays frozen, balanced and free of answer leaks."""

from __future__ import annotations

import hashlib
import json
from collections import Counter

from opspilot_ai.evaluation.failure_model import CHAIN, held_out_mechanisms, known_mechanisms
from opspilot_ai.evaluation.heldout_v2 import (
    DATA_PATH,
    NEW_MECHANISMS,
    REPORT_PATH,
    build_cases,
    render_cases,
)
from opspilot_ai.evaluation.split_catalog import heldout_only_mechanisms


def test_committed_cases_match_the_generator_and_the_report() -> None:
    text = render_cases()
    assert DATA_PATH.read_text() == text
    report = json.loads(REPORT_PATH.read_text())
    assert report["sha256"] == hashlib.sha256(text.encode()).hexdigest()


def test_every_fault_type_hits_every_service() -> None:
    cases = [c for c in build_cases() if not c.expected_healthy]
    seen = Counter((c.expected_root_cause.service, c.expected_root_cause.fault_type) for c in cases)
    for service in CHAIN:
        for fault in ("latency", "error", "cpu", "memory", "crash"):
            assert seen[(service, fault)] >= 4, (service, fault)


def test_new_mechanisms_are_new_and_answers_do_not_leak() -> None:
    earlier = (*known_mechanisms(), *held_out_mechanisms(), *heldout_only_mechanisms())
    new = {m.mechanism for m in NEW_MECHANISMS}
    assert len(new) == 10
    assert not new & {m.mechanism for m in earlier}
    for case in build_cases():
        logs = " ".join(line for s in case.signals.values() for line in s.logs)
        for name in case.mechanism.split("+"):
            assert not name or name not in logs
        assert case.symptom_description() == case.symptom
