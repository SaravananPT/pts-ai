"""Version freeze for the historical architectures (Phase 15, G5).

The live numbers in benchmarks/frozen/ were produced by specific prompts and
output schemas. Phase 15 adds an *evidence-gated* reasoning profile as a new,
separately-named variant; the historical ids (``llm_single``, ``v2``, ``v3``,
``v4``) must keep emitting byte-identical prompts and schemas so their recorded
results stay reproducible. These golden hashes were captured from main @ 5d25279
before any Phase-15 change. If one fails, a historical architecture was altered:
version it under a new id instead of editing it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel

from opspilot_ai.architectures.llm_single_call import LLMSingleCall
from opspilot_ai.architectures.v3_sequential import V3Sequential
from opspilot_ai.architectures.v4_langgraph import V4LangGraph
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.production_catalog import build_production_suite
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.topology import default_topology


class _RecordingInvoker:
    """Captures every (system, user, schema) and returns a fixed, valid answer."""

    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.calls: list[tuple[str, str, str, str]] = []
        self._answers = answers

    async def structured_call(
        self, _model: Any, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any], int, int]:
        schema_json = json.dumps(schema.model_json_schema(), sort_keys=True)
        self.calls.append((schema.__name__, system, user, schema_json))
        return dict(self._answers.get(schema.__name__, {})), 10, 5


class _Model:
    model = "fake"


_ANSWERS: dict[str, dict[str, Any]] = {
    "_TelemetryFindings": {"summary": "s", "suspect_services": ["payment-service"]},
    "_DependencyFindings": {"analysis": "a", "likely_origin": "payment-service"},
    "_Findings": {"summary": "s", "suspect_services": ["payment-service"]},
    "_RootCause": {"root_cause_service": "payment-service", "fault_type": "latency"},
    "_Critique": {"valid": True, "reason": "ok"},
    "_Diagnosis": {"root_cause_service": "payment-service", "fault_type": "latency"},
}


def _digest(calls: list[tuple[str, str, str, str]]) -> str:
    # V4's two specialists run concurrently; sort so the digest is order-free.
    return hashlib.sha256(json.dumps(sorted(calls)).encode()).hexdigest()


async def _run(arch_name: str) -> str:
    case = build_production_suite()[0]
    tel = FixtureTelemetry(case)
    topo = default_topology()
    inv = _RecordingInvoker(_ANSWERS)
    arch: Any
    if arch_name == "v4":
        arch = V4LangGraph(_Model(), tel, topo, invoker=inv)  # type: ignore[arg-type]
    elif arch_name == "v3":
        arch = V3Sequential(_Model(), tel, topo, invoker=inv)  # type: ignore[arg-type]
    else:
        arch = LLMSingleCall(_Model(), tel, topo, invoker=inv)  # type: ignore[arg-type]
    await arch.investigate(Incident(incident_id="INC-freeze", description=case.symptom))
    return _digest(inv.calls)


GOLDEN = {
    "v4": "d38eb1bc9ccdd3b8a627df98d1c74c7f620b0d9b7a5a2b421f40e233266e390b",
    "v3": "bc6808ad09c0e87d6edc61a2ed9e19afdbbdefaba967af3b4d4bf6c8892d0145",
    "llm_single": "b311190ad44846233fa5fc92ebb3724d58190edf5131eae6bdfa293a34060cd8",
}


async def test_historical_v4_prompts_and_schemas_unchanged() -> None:
    assert await _run("v4") == GOLDEN["v4"]


async def test_historical_v3_prompts_and_schemas_unchanged() -> None:
    assert await _run("v3") == GOLDEN["v3"]


async def test_historical_llm_single_prompts_and_schemas_unchanged() -> None:
    assert await _run("llm_single") == GOLDEN["llm_single"]
