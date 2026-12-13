"""Phase 15: runbook retrieval evaluation + verified-only memory recall."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from opspilot_ai.evaluation import retrieval_eval
from opspilot_ai.knowledge.runbooks import default_runbooks
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.remediation.planner import _FAULT_RISK
from opspilot_ai.schemas.remediation import ResolutionReport, VerificationResult


def test_every_supported_fault_has_a_runbook() -> None:
    covered = {f for r in default_runbooks().all() for f in r.fault_types}
    assert set(_FAULT_RISK) <= covered  # the cpu gap found by retrieval_eval


def test_retrieval_eval_reproduces_and_retriever_ceiling_is_perfect() -> None:
    fresh = json.loads(json.dumps(asyncio.run(retrieval_eval.evaluate())))
    assert fresh == json.loads(Path(retrieval_eval.RESULTS).read_text())
    for split in fresh["splits"].values():
        assert split["oracle_query_true_fault"]["p_at_1"] == 1.0


def _report(incident: str, resolved: bool) -> ResolutionReport:
    r = ResolutionReport(incident_id=incident)
    r.diagnosed_service, r.diagnosed_fault = "payment-service", "latency"
    r.executed = True
    r.approved = True
    r.authorized = True
    r.verification = VerificationResult(
        recovered=resolved, outcome="recovered" if resolved else "not_recovered", detail="x"
    )
    return r


def test_recall_only_verified_resolutions(tmp_path: Path) -> None:
    mem = IncidentMemory(tmp_path / "m.db")
    mem.record(_report("INC-failed", resolved=False))
    mem.record(_report("INC-ok", resolved=True))
    every = mem.find_similar("payment-service", "latency")
    verified = mem.find_similar("payment-service", "latency", resolved_only=True)
    assert {r.incident_id for r in every} == {"INC-failed", "INC-ok"}
    assert [r.incident_id for r in verified] == ["INC-ok"]
