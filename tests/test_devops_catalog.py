"""Tests for the realistic DevOps incident catalog and offline evaluation."""

from __future__ import annotations

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.evaluation.devops_catalog import (
    FixtureTelemetry,
    build_catalog,
    stratified_subset,
)
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.schemas.incident import Incident


def test_catalog_is_reproducible_and_sized() -> None:
    a = build_catalog(100, seed=2026)
    b = build_catalog(100, seed=2026)
    assert len(a) == 100
    assert [c.id for c in a] == [c.id for c in b]
    assert {c.id for c in a} == {c.id for c in a}  # unique ids
    assert len({c.id for c in a}) == 100


def test_stratified_subset_is_balanced_and_identical_across_calls() -> None:
    # The live-run subset must be class-balanced and byte-for-byte identical every
    # time it is built, so every architecture is scored on the SAME incidents.
    catalog = build_catalog(100, seed=2026)
    a = stratified_subset(catalog, 2, seed=2026)
    b = stratified_subset(catalog, 2, seed=2026)
    assert [c.id for c in a] == [c.id for c in b]  # deterministic
    classes = {c.incident_class for c in catalog}
    counts = {cls: sum(1 for c in a if c.incident_class == cls) for cls in classes}
    assert all(n == 2 for n in counts.values())  # exactly 2 per class
    assert len(a) == 2 * len(classes)
    # The 12-incident live plan = 2 per class across the 6 incident classes.
    assert len(a) == 12


def test_catalog_covers_real_devops_categories() -> None:
    cats = {c.category for c in build_catalog(100)}
    # A spread of real failure modes, not relabeled sim faults.
    expected = {
        "oom-kill",
        "cert-expiry",
        "disk-full",
        "dns-failure",
        "rate-limit",
        "conn-pool-exhaustion",
        "deploy-regression",
        "dependency-outage",
    }
    assert expected <= cats
    assert len(cats) >= 15


def test_ground_truth_and_no_leakage() -> None:
    for c in build_catalog(100):
        # Expected fault_type is one the architectures classify.
        assert c.expected_root_cause.fault_type in {"latency", "error", "crash", "cpu", "memory"}
        # The anonymized id + symptom never name the root cause.
        desc = c.symptom_description().lower()
        assert c.expected_root_cause.service not in desc
        assert c.expected_root_cause.fault_type not in desc
        assert c.expected_root_cause.service not in c.id


def test_signature_lives_in_logs() -> None:
    # The DevOps-specific signal is in the root service's logs (what lets a
    # log-reading agent beat metrics-only V1).
    cases = {c.category: c for c in build_catalog(100)}
    oom = cases["oom-kill"]
    root_logs = " ".join(oom.signals[oom.expected_root_cause.service].logs).lower()
    assert "oom" in root_logs or "out of memory" in root_logs


async def test_fixture_telemetry_serves_metrics_and_logs() -> None:
    case = build_catalog(100)[0]
    tele = FixtureTelemetry(case)
    root = case.expected_root_cause.service
    m = await tele.fetch_metrics(root)
    assert m.service == root
    logs = await tele.fetch_logs(root)
    assert logs == [] or "message" in logs[0]


async def test_v1_runs_catalog_offline() -> None:
    # V1 (deterministic, no LLM, no Docker) scores every case via fixtures.
    for case in build_catalog(20):
        arch = build_architecture("v1", telemetry=FixtureTelemetry(case))
        diag = await arch.investigate(
            Incident(incident_id="x", description=case.symptom_description())
        )
        outcome = score_diagnosis(case, diag)
        assert outcome.status in {"correct", "incorrect", "abstained"}
