"""Tests for persistent incident memory (temp SQLite DB)."""

from __future__ import annotations

from pathlib import Path

from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.schemas.remediation import (
    RemediationAction,
    ResolutionReport,
    VerificationResult,
)


def _report(incident_id: str, service: str, fault: str, resolved: bool) -> ResolutionReport:
    return ResolutionReport(
        incident_id=incident_id,
        diagnosed_service=service,
        diagnosed_fault=fault,
        action=RemediationAction(action_type="restart_service", target=service),
        executed=resolved,
        verification=VerificationResult(recovered=resolved, detail="ok" if resolved else "no"),
    )


def test_record_and_recent(tmp_path: Path) -> None:
    mem = IncidentMemory(tmp_path / "m.db")
    mem.record(_report("i1", "payment-service", "latency", True))
    mem.record(_report("i2", "order-service", "error", False))
    recent = mem.recent()
    assert len(recent) == 2
    assert recent[0].incident_id == "i2"  # newest first


def test_find_similar_matches_service_and_fault(tmp_path: Path) -> None:
    mem = IncidentMemory(tmp_path / "m.db")
    mem.record(_report("i1", "payment-service", "latency", True))
    mem.record(_report("i2", "payment-service", "latency", True))
    mem.record(_report("i3", "order-service", "error", False))

    similar = mem.find_similar("payment-service", "latency")
    assert {r.incident_id for r in similar} == {"i1", "i2"}
    assert all(r.resolved for r in similar)


def test_find_similar_empty_when_no_match(tmp_path: Path) -> None:
    mem = IncidentMemory(tmp_path / "m.db")
    mem.record(_report("i1", "payment-service", "latency", True))
    assert mem.find_similar("inventory-service", "cpu") == []


def test_persists_across_instances(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    IncidentMemory(db).record(_report("i1", "payment-service", "latency", True))
    # A fresh instance over the same file sees the earlier record.
    assert len(IncidentMemory(db).recent()) == 1
