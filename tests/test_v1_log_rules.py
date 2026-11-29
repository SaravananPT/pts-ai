"""Tests for the deterministic V1+log-rules baseline (P11-8)."""

from __future__ import annotations

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry, build_catalog
from opspilot_ai.schemas.incident import Incident


def _case(category: str):  # type: ignore[no-untyped-def]
    return next(c for c in build_catalog(100) if c.category == category)


async def test_v1_log_rules_classifies_memory_from_log_signature() -> None:
    oom = _case("oom-kill")
    arch = build_architecture("v1_log_rules", telemetry=FixtureTelemetry(oom))
    diag = await arch.investigate(Incident(incident_id="x", description=oom.symptom_description()))
    assert diag.top_hypothesis is not None
    assert diag.top_hypothesis.fault_type == "memory"  # from "OOMKilled" log signature


async def test_v1_alone_cannot_classify_memory() -> None:
    # V1 reads only metrics; an OOM presents as a crash/latency, never 'memory'.
    oom = _case("oom-kill")
    arch = build_architecture("v1", telemetry=FixtureTelemetry(oom))
    diag = await arch.investigate(Incident(incident_id="x", description=oom.symptom_description()))
    assert diag.top_hypothesis is None or diag.top_hypothesis.fault_type != "memory"


async def test_v1_log_rules_runs_whole_catalog_offline() -> None:
    # Deterministic, no LLM, no Docker: a strong rule-engine baseline for H2.
    cases = build_catalog(20)
    for case in cases:
        arch = build_architecture("v1_log_rules", telemetry=FixtureTelemetry(case))
        incident = Incident(incident_id="x", description=case.symptom_description())
        diag = await arch.investigate(incident)
        assert diag.architecture == "v1_log_rules"
        assert diag.cost_usd == 0.0
