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


def test_no_memory_leakage_into_diagnosis_or_evaluation() -> None:
    """Incident memory is POST-diagnosis operator context only. If an architecture
    or an evaluator ever read it, stored (labelled) resolutions could leak into a
    benchmark. Guard that structurally: no such module may import it."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "opspilot_ai"
    offenders = []
    for pkg in ("architectures", "evaluation", "routing", "guardrails"):
        for f in (root / pkg).rglob("*.py"):
            for node in ast.walk(ast.parse(f.read_text())):
                mods = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                if any(m.startswith("opspilot_ai.memory") for m in mods):
                    offenders.append(str(f.relative_to(root)))
    assert offenders == []
