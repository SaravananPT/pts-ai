"""The interview walkthroughs quote docs/interview/examples.json. Re-derive the
deterministic parts from the live code so the docs cannot silently drift."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.guardrails.evidence_validation import assess_evidence, validate_claim
from opspilot_ai.routing.evidence_router import decide_route, root_candidates
from opspilot_ai.tools.topology import default_topology

EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "interview" / "examples.json"


@pytest.mark.parametrize(
    "case_id",
    ["p15-dev-001", "p15-dev-018", "p15-dev-009", "p15-dev-041", "p15-dev-037", "p15-dev-029"],
)
async def test_quoted_gate_and_route_match_the_code(case_id: str) -> None:
    quoted = json.loads(EXAMPLES.read_text())["evidence_gate_and_router"][case_id]
    case = {c.id: c for c in build_split("dev")}[case_id]
    topo = default_topology()
    _, _, evidence, _ = await collect_initial_evidence(FixtureTelemetry(case), topo, with_ids=True)
    a = assess_evidence(evidence, topo.names())
    assert a.system_state == quoted["system_state"]
    assert a.render() == quoted["intermediate_assessment"]
    assert root_candidates(a) == quoted["root_candidates"]
    w = quoted["claims"]["wrong_claim"]
    svc, fault = w["claim"].split("/")
    v = validate_claim(svc, fault, a)
    assert (v.passed, v.confidence_cap()) == (w["passed"], w["confidence_cap"])
    if a.system_state == "healthy" and not a.contradictions:
        assert decide_route(a, None).tier == quoted["route"]["tier"]
