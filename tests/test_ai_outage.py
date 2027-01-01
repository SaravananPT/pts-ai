"""When the AI provider is down, the free rules still answer, and nothing is restarted."""

from __future__ import annotations

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry, ServiceSignal
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.routing.evidence_router import EvidenceRouter
from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.tools.topology import default_topology

TOPO = default_topology()


class _Down(Architecture):
    name = "down"

    async def investigate(self, incident: Incident) -> Diagnosis:
        raise TimeoutError("provider unavailable")


async def _run(case: DevOpsCase) -> Diagnosis:
    telemetry = FixtureTelemetry(case)
    router = EvidenceRouter(telemetry, TOPO, V1PlusLogRules(telemetry, TOPO), _Down(), mid=_Down())
    return await router.investigate(Incident(incident_id="I", description="checkout failing"))


async def test_every_case_gets_an_answer_and_unconfirmed_ones_are_never_acted_on() -> None:
    degraded = 0
    for case in build_split("dev"):
        diagnosis = await _run(case)
        if diagnosis.degraded_reason is None:
            continue
        degraded += 1
        assert "AI unavailable (TimeoutError)" in diagnosis.degraded_reason
        assert plan_remediation(diagnosis).action is None
    assert degraded > 0


async def test_monitoring_outage_never_proposes_a_restart() -> None:
    case = build_split("dev")[0]
    dark = {n: ServiceSignal(service=n, reachable=False, total_requests=0) for n in TOPO.names()}
    diagnosis = await _run(case.model_copy(update={"signals": dark}))
    assert plan_remediation(diagnosis).action is None
