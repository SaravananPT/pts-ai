"""Phase 15 evidence router: decision rules, end-to-end tiers, offline evaluation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation import hard_cases, heldout_v2, routing_eval
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.routing.evidence_router import (
    TIER_HEALTHY,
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


async def test_alarming_log_on_a_healthy_system_costs_nothing_but_is_reported() -> None:
    mid, heavy = _Tier("mid"), _Tier("heavy")
    r, d = await _route(_case("healthy-noisy"), mid, heavy)
    assert d.verdict is Verdict.HEALTHY and mid.calls == heavy.calls == 0
    assert r.last_decision is not None and "log signature" in r.last_decision.reason


def _unfamiliar() -> Any:
    """A memory failure the rules can only see as slowness."""
    return next(c for c in hard_cases.build_cases() if c.mechanism == "session-hoarding")


async def test_unfamiliar_logs_get_one_llm_call_and_never_trigger_an_action() -> None:
    case = _unfamiliar()
    root = case.expected_root_cause.service
    mid, heavy = _Tier("mid", root, "memory"), _Tier("heavy")
    _, d = await _route(case, mid, heavy)
    assert (mid.calls, heavy.calls, d.llm_calls) == (1, 0, 1)
    assert d.top_hypothesis is not None and d.top_hypothesis.fault_type == "memory"
    assert d.top_hypothesis.confidence <= 0.5  # only the LLM saw it
    assert plan_remediation(d).action is None


async def test_rules_answer_stands_when_the_llm_answer_does_not_fit() -> None:
    case = _unfamiliar()
    others = [s for s in TOPO.names() if s != case.expected_root_cause.service]
    for wrong in (*others, None):  # a symptom or healthy service, or no answer
        mid, heavy = _Tier("mid", wrong, "error"), _Tier("heavy")
        _, d = await _route(case, mid, heavy)
        assert d.top_hypothesis is not None
        assert d.top_hypothesis.service == case.expected_root_cause.service
        assert (heavy.calls, d.llm_calls) == (0, 1)


async def test_a_service_that_still_answers_is_not_accepted_as_crashed() -> None:
    case = next(c for c in heldout_v2.build_cases() if c.mechanism == "config-error")
    mid, heavy = _Tier("mid", case.expected_root_cause.service, "crash"), _Tier("heavy")
    _, d = await _route(case, mid, heavy)
    assert d.top_hypothesis is None or d.top_hypothesis.fault_type != "crash"


async def test_mid_answer_rejected_by_gate_escalates_to_heavy_and_folds_cost() -> None:
    # Find a dev case routed to mid; give mid an unsupported claim.
    for case in build_split("dev"):
        mid, heavy = _Tier("mid", "api-gateway", "crash"), _Tier("heavy")
        r, d = await _route(case, mid, heavy)
        decision = r.last_decision
        if decision and decision.tier == TIER_MID and not decision.probe_confirmed:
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
