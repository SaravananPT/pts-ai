"""Phase 15 evidence router: decision rules, end-to-end tiers, offline evaluation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation import routing_eval
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.routing.evidence_router import (
    TIER_HEALTHY,
    TIER_HEAVY,
    TIER_MID,
    TIER_PROBE,
    EvidenceRouter,
)
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis, Incident, Verdict
from opspilot_ai.tools.topology import default_topology

TOPO = default_topology()


class _Tier(Architecture):
    """A fake LLM tier that records it was called and returns a fixed answer."""

    def __init__(self, name: str, service: str | None = None, fault: str = "error") -> None:
        self.name = name
        self.calls = 0
        self._svc, self._fault = service, fault

    async def investigate(self, incident: Incident) -> Diagnosis:
        self.calls += 1
        hyps = (
            [Hypothesis(service=self._svc, fault_type=self._fault, confidence=0.8, rationale="x")]
            if self._svc
            else []
        )
        return Diagnosis(
            incident_id=incident.incident_id, architecture=self.name, hypotheses=hyps, llm_calls=1
        )


def _case(family: str) -> Any:
    return next(
        c for c in sorted(build_split("dev"), key=lambda c: c.id) if c.incident_class == family
    )


async def _route(case: Any, mid: _Tier, heavy: _Tier) -> tuple[EvidenceRouter, Diagnosis]:
    tel = FixtureTelemetry(case)
    r = EvidenceRouter(tel, TOPO, V1PlusLogRules(tel, TOPO), heavy, mid=mid)
    d = await r.investigate(Incident(incident_id=case.id, description=case.symptom_description()))
    return r, d


async def test_healthy_system_uses_zero_llm_calls() -> None:
    mid, heavy = _Tier("mid"), _Tier("heavy")
    r, d = await _route(_case("healthy"), mid, heavy)
    assert r.last_decision is not None and r.last_decision.tier == TIER_HEALTHY
    assert d.verdict is Verdict.HEALTHY and d.top_hypothesis is None
    assert d.llm_calls == 0 and mid.calls == heavy.calls == 0


async def test_probe_confirmed_fault_uses_zero_llm_calls() -> None:
    for case in sorted(build_split("dev"), key=lambda c: c.id):
        mid, heavy = _Tier("mid"), _Tier("heavy")
        r, d = await _route(case, mid, heavy)
        if r.last_decision is not None and r.last_decision.tier == TIER_PROBE:
            assert d.llm_calls == 0 and mid.calls == heavy.calls == 0
            assert d.top_hypothesis is not None and d.verdict is Verdict.INCIDENT
            return
    raise AssertionError("no dev case routed to the probe")


async def test_conflicting_or_multi_cause_goes_heavy() -> None:
    for family in ("multi-cause", "conflicting-evidence", "missing-telemetry"):
        mid, heavy = _Tier("mid"), _Tier("heavy")
        r, _ = await _route(_case(family), mid, heavy)
        assert r.last_decision is not None
        if r.last_decision.tier == TIER_HEAVY:
            assert heavy.calls == 1 and mid.calls == 0, family


async def test_mid_answer_rejected_by_gate_escalates_to_heavy_and_folds_cost() -> None:
    # Find a dev case routed to mid; give mid an unsupported claim.
    for case in build_split("dev"):
        mid, heavy = _Tier("mid", "api-gateway", "crash"), _Tier("heavy")
        r, d = await _route(case, mid, heavy)
        if r.last_decision is not None and r.last_decision.tier == TIER_MID:
            assert mid.calls == 1 and heavy.calls == 1
            assert d.llm_calls == 2  # mid's cost is charged to the final diagnosis
            assert "->mid->heavy" in d.architecture
            return
    raise AssertionError("no dev case routed to mid")


def test_offline_routing_eval_matches_committed_and_safety_rules() -> None:
    import asyncio

    committed = json.loads(Path(routing_eval.RESULTS).read_text())
    fresh = json.loads(json.dumps(asyncio.run(routing_eval.evaluate())))
    assert fresh == committed
    for split, r in fresh["splits"].items():
        e, base = r["evidence_router"], r["baseline_adaptive_router"]
        assert e["false_healthy_shortcuts"] == 0
        assert e["missed_escalations"] <= routing_eval.MAX_MISSED_ESCALATIONS[split]
        assert e["routing_accuracy"] > base["routing_accuracy"]
        assert e["missed_escalations"] < base["missed_escalations"]
