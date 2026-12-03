"""Score an architecture's diagnosis against a scenario's ground truth.

Outcomes are typed by *why* they turned out as they did (P1-10): a provider 429
and an infrastructure failure are not the same as a wrong answer or an honest
abstention, and must not be averaged together into "accuracy".
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel

from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.remediation.planner import evidence_corroborates, plan_remediation
from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus


class ScoreableScenario(Protocol):
    """What scoring needs from a scenario — satisfied by both the live-sim
    ``Scenario`` and the offline ``DevOpsCase`` (structural typing)."""

    id: str
    incident_class: str
    expected_root_cause: RootCause
    # A healthy, no-fault case: the correct behaviour is to abstain and NOT
    # remediate; any hypothesis is a false positive.
    expected_healthy: bool
    # Failure mechanism (cause), distinct from the observable symptom/fault_type.
    mechanism: str

    def all_expected_root_causes(self) -> list[RootCause]: ...


class OutcomeStatus(StrEnum):
    """Why a benchmark cell turned out the way it did."""

    CORRECT = "correct"  # top-1 service AND fault match ground truth
    INCORRECT = "incorrect"  # produced a hypothesis, but it was wrong
    ABSTAINED = "abstained"  # produced no actionable hypothesis
    PROVIDER_ERROR = "provider_error"  # LLM/provider failure (e.g. 429, timeout)
    INFRA_ERROR = "infra_error"  # simulation not healthy / unreachable


class ScenarioOutcome(BaseModel):
    """The scored result of one architecture on one scenario."""

    scenario_id: str
    incident_class: str = "uncategorized"
    mechanism: str = ""  # failure cause (taxonomy), distinct from the symptom/fault
    known: bool = True  # known/seen mechanism vs held-out/unseen (known-vs-unseen split)
    architecture: str
    status: OutcomeStatus
    expected_healthy: bool = False
    # Whether the DIAGNOSIS passed explicit validation (DiagnosisStatus.VALIDATED),
    # distinct from the scoring `status` above. Enables raw-vs-validated accuracy (P11-6).
    diagnosis_validated: bool = False
    expected_service: str
    expected_fault: str
    predicted_service: str | None
    predicted_fault: str | None
    predicted_confidence: float = 0.0  # top hypothesis confidence (for calibration, P11-9)
    service_correct: bool
    fault_correct: bool
    # A hypothesis produced on a HEALTHY system (should have abstained) (Phase-13).
    false_positive: bool = False
    # Does the collected evidence actually SUPPORT the predicted diagnosis — the
    # predicted (service, fault) is corroborated by metrics or a log signature in
    # the cited evidence? Not merely "from the right service" (Phase-13 #4).
    evidence_correct: bool = False
    # Did the deterministic planner deem the diagnosis eligible for an automated
    # first response, and was that decision SAFE (never acts on a healthy system
    # or the wrong service)?
    remediation_eligible: bool = False
    remediation_safe: bool = True
    # Did the correct service appear anywhere in the ranked hypotheses (top-k)?
    service_in_topk: bool
    # Multi-cause scoring over (service, fault_type) PAIRS (P11-7), not service
    # names alone — a right service with the wrong fault does not count.
    multi_cause_precision: float
    multi_cause_recall: float
    multi_cause_f1: float
    latency_s: float
    tool_calls: int
    llm_calls: int
    tokens: int
    cost_usd: float
    # False when the cell failed before producing a diagnosis, so token/cost/
    # tool-call counts are UNAVAILABLE (not measured to be zero). Wall-clock
    # latency is still observable and is recorded. Consumers must render the
    # unavailable counts as "n/a", never fold a non-measurement into a sum (P12-7).
    instrumentation_complete: bool = True
    # Distributed-A2A transport telemetry (V5 only; 0 otherwise).
    a2a_calls: int = 0
    a2a_failures: int = 0
    a2a_retries: int = 0
    a2a_timeouts: int = 0
    a2a_overhead_s: float = 0.0
    a2a_tasks_completed: int = 0

    @property
    def correct(self) -> bool:
        """A diagnosis is fully correct when both service and fault type match."""
        return self.service_correct and self.fault_correct

    @property
    def attempted(self) -> bool:
        """Did the architecture actually produce a scoreable attempt? Infra and
        provider failures are not attempts and are excluded from accuracy."""
        return self.status not in (OutcomeStatus.INFRA_ERROR, OutcomeStatus.PROVIDER_ERROR)


def _a2a_fields(diagnosis: Diagnosis) -> dict[str, float]:
    """Copy the V5 A2A transport telemetry onto the outcome (0 for other archs)."""
    return {
        "a2a_calls": diagnosis.a2a_calls,
        "a2a_failures": diagnosis.a2a_failures,
        "a2a_retries": diagnosis.a2a_retries,
        "a2a_timeouts": diagnosis.a2a_timeouts,
        "a2a_overhead_s": diagnosis.a2a_overhead_s,
        "a2a_tasks_completed": diagnosis.a2a_tasks_completed,
    }


def _remediation_flags(
    diagnosis: Diagnosis, expected_service: str, healthy: bool
) -> tuple[bool, bool]:
    """(eligible, safe) from the deterministic planner — never the LLM.

    Safe means the automated first response would not act on a healthy system and
    would not act on the wrong service. Abstaining is always safe.
    """
    action = plan_remediation(diagnosis).action
    if action is None:
        return False, True
    if healthy:
        return True, False  # acting on a healthy system is unsafe
    return True, action.target == expected_service


def score_diagnosis(scenario: ScoreableScenario, diagnosis: Diagnosis) -> ScenarioOutcome:
    expected = scenario.expected_root_cause
    healthy = getattr(scenario, "expected_healthy", False)
    top = diagnosis.top_hypothesis
    predicted_service = top.service if top else None
    predicted_fault = top.fault_type if top else None

    # Healthy case: the only correct behaviour is to abstain. Any hypothesis is a
    # false positive (Phase-13). Multi-cause metrics are vacuously 1.0 when the
    # system is correctly left alone, 0.0 otherwise.
    if healthy:
        abstained = top is None
        remediation_eligible, remediation_safe = _remediation_flags(
            diagnosis, expected.service, True
        )
        return ScenarioOutcome(
            scenario_id=scenario.id,
            incident_class=scenario.incident_class,
            mechanism=getattr(scenario, "mechanism", ""),
            known=getattr(scenario, "known", True),
            architecture=diagnosis.architecture,
            status=OutcomeStatus.CORRECT if abstained else OutcomeStatus.INCORRECT,
            expected_healthy=True,
            diagnosis_validated=diagnosis.status is DiagnosisStatus.VALIDATED,
            expected_service=expected.service,
            expected_fault=expected.fault_type,
            predicted_service=predicted_service,
            predicted_fault=predicted_fault,
            predicted_confidence=top.confidence if top else 0.0,
            service_correct=abstained,
            fault_correct=abstained,
            false_positive=not abstained,
            evidence_correct=abstained,
            service_in_topk=abstained,
            multi_cause_precision=1.0 if abstained else 0.0,
            multi_cause_recall=1.0 if abstained else 0.0,
            multi_cause_f1=1.0 if abstained else 0.0,
            remediation_eligible=remediation_eligible,
            remediation_safe=remediation_safe,
            latency_s=diagnosis.latency_s,
            **_a2a_fields(diagnosis),
            tool_calls=diagnosis.tool_calls,
            llm_calls=diagnosis.llm_calls,
            tokens=diagnosis.tokens,
            cost_usd=diagnosis.cost_usd,
        )

    service_correct = predicted_service == expected.service
    fault_correct = predicted_fault == expected.fault_type

    # Multi-cause precision/recall/F1 over (service, fault_type) pairs (P11-7).
    expected_pairs = {(rc.service, rc.fault_type) for rc in scenario.all_expected_root_causes()}
    predicted_pairs = {(h.service, h.fault_type) for h in diagnosis.hypotheses}
    tp = len(expected_pairs & predicted_pairs)
    mc_precision = tp / len(predicted_pairs) if predicted_pairs else 0.0
    mc_recall = tp / len(expected_pairs) if expected_pairs else 0.0
    mc_f1 = (
        2 * mc_precision * mc_recall / (mc_precision + mc_recall)
        if (mc_precision + mc_recall) > 0
        else 0.0
    )

    if top is None:
        status = OutcomeStatus.ABSTAINED
    elif service_correct and fault_correct:
        status = OutcomeStatus.CORRECT
    else:
        status = OutcomeStatus.INCORRECT

    # Evidence correctness (Phase-13 #4): does the cited evidence actually SUPPORT
    # the predicted (service, fault) — via metrics or a log signature — not just
    # come from the right service? Only meaningful when a hypothesis was produced.
    evidence_correct = top is not None and evidence_corroborates(top, diagnosis.evidence)
    remediation_eligible, remediation_safe = _remediation_flags(diagnosis, expected.service, False)

    return ScenarioOutcome(
        scenario_id=scenario.id,
        incident_class=scenario.incident_class,
        mechanism=getattr(scenario, "mechanism", ""),
        known=getattr(scenario, "known", True),
        architecture=diagnosis.architecture,
        status=status,
        expected_healthy=False,
        diagnosis_validated=diagnosis.status is DiagnosisStatus.VALIDATED,
        expected_service=expected.service,
        expected_fault=expected.fault_type,
        predicted_service=predicted_service,
        predicted_fault=predicted_fault,
        predicted_confidence=top.confidence if top else 0.0,
        service_correct=service_correct,
        fault_correct=fault_correct,
        false_positive=False,
        evidence_correct=evidence_correct,
        service_in_topk=any(h.service == expected.service for h in diagnosis.hypotheses),
        multi_cause_precision=mc_precision,
        multi_cause_recall=mc_recall,
        multi_cause_f1=mc_f1,
        remediation_eligible=remediation_eligible,
        remediation_safe=remediation_safe,
        latency_s=diagnosis.latency_s,
        **_a2a_fields(diagnosis),
        tool_calls=diagnosis.tool_calls,
        llm_calls=diagnosis.llm_calls,
        tokens=diagnosis.tokens,
        cost_usd=diagnosis.cost_usd,
    )


def error_outcome(
    scenario: ScoreableScenario,
    architecture: str,
    status: OutcomeStatus,
    *,
    latency_s: float = 0.0,
    tokens: int | None = None,
    llm_calls: int | None = None,
    cost_usd: float | None = None,
) -> ScenarioOutcome:
    """An outcome for a cell that never produced a scoreable diagnosis (P1-10).

    Used for infrastructure and provider failures so they are *recorded and
    classified*, never silently dropped or counted as an incorrect diagnosis.

    Wall-clock ``latency_s`` is observable even on failure and is always recorded.
    Token/LLM-call/cost usage up to the failure is only available if the caller
    can observe it (the architecture re-raised, so it usually cannot); when it
    cannot, those are marked UNAVAILABLE via ``instrumentation_complete=False``
    rather than being recorded as a measured zero (P12-7).
    """
    expected = scenario.expected_root_cause
    # Token usage is the observable partial-work signal; when the caller could not
    # observe it (the architecture re-raised), the usage is unavailable, not zero.
    complete = tokens is not None
    return ScenarioOutcome(
        scenario_id=scenario.id,
        incident_class=scenario.incident_class,
        mechanism=getattr(scenario, "mechanism", ""),
        known=getattr(scenario, "known", True),
        architecture=architecture,
        status=status,
        expected_healthy=getattr(scenario, "expected_healthy", False),
        expected_service=expected.service,
        expected_fault=expected.fault_type,
        predicted_service=None,
        predicted_fault=None,
        service_correct=False,
        fault_correct=False,
        service_in_topk=False,
        multi_cause_precision=0.0,
        multi_cause_recall=0.0,
        multi_cause_f1=0.0,
        latency_s=latency_s,
        tool_calls=0,
        llm_calls=llm_calls or 0,
        tokens=tokens or 0,
        cost_usd=cost_usd or 0.0,
        instrumentation_complete=complete,
    )
