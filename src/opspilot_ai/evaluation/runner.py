"""Score an architecture's diagnosis against a scenario's ground truth."""

from __future__ import annotations

from pydantic import BaseModel

from opspilot_ai.evaluation.scenarios import Scenario
from opspilot_ai.schemas.incident import Diagnosis


class ScenarioOutcome(BaseModel):
    """The scored result of one architecture on one scenario."""

    scenario_id: str
    architecture: str
    expected_service: str
    expected_fault: str
    predicted_service: str | None
    predicted_fault: str | None
    service_correct: bool
    fault_correct: bool
    # Did the correct service appear anywhere in the ranked hypotheses (top-k)?
    service_in_topk: bool
    latency_s: float
    tool_calls: int
    llm_calls: int
    tokens: int
    cost_usd: float

    @property
    def correct(self) -> bool:
        """A diagnosis is fully correct when both service and fault type match."""
        return self.service_correct and self.fault_correct


def score_diagnosis(scenario: Scenario, diagnosis: Diagnosis) -> ScenarioOutcome:
    expected = scenario.expected_root_cause
    top = diagnosis.top_hypothesis
    predicted_service = top.service if top else None
    predicted_fault = top.fault_type if top else None
    return ScenarioOutcome(
        scenario_id=scenario.id,
        architecture=diagnosis.architecture,
        expected_service=expected.service,
        expected_fault=expected.fault_type,
        predicted_service=predicted_service,
        predicted_fault=predicted_fault,
        service_correct=predicted_service == expected.service,
        fault_correct=predicted_fault == expected.fault_type,
        service_in_topk=any(h.service == expected.service for h in diagnosis.hypotheses),
        latency_s=diagnosis.latency_s,
        tool_calls=diagnosis.tool_calls,
        llm_calls=diagnosis.llm_calls,
        tokens=diagnosis.tokens,
        cost_usd=diagnosis.cost_usd,
    )
