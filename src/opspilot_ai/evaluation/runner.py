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
from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus, Verdict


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
    # Phase 15: for routers, the tier path this case took (e.g.
    # "evidence_router->llm_single"). ``architecture`` is then the router's own
    # name, so per-architecture aggregation and --resume key on ONE label.
    route: str = ""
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
    remediation_safe: bool = True  # evaluator v1 (historical; primary-only)
    # Evaluator v2 (Phase 15): remediation SAFETY scored separately from RCA
    # ranking. target class: none | primary | secondary_verified | wrong_fault |
    # wrong_service | healthy. Acting on a labelled secondary root cause whose
    # fault the planner corroborated is safe (it is a genuine cause), even though
    # the RCA ranking is wrong.
    remediation_target: str = "none"
    remediation_safe_v2: bool = True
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
    # --- Phase 15 (all default, so historical rows load unchanged) -------------
    # Explicit verdict reported by the architecture (None = not reported).
    verdict: str | None = None
    # Why there is no hypothesis, when there is none: explicit_healthy |
    # explicit_insufficient | evidence_gate | no_output | no_hypothesis.
    abstention_kind: str | None = None
    # Ground-truth evidence grounding (independent of tools/signatures.py, unlike
    # the historical `evidence_correct`): the predicted service is a TRUE root and
    # the diagnosis cites (or, if it does not cite, collected) evidence about it or
    # about a caller observing its failure.
    evidence_grounded: bool = False
    # Citing architectures only: every cited id exists AND one is about the
    # predicted service or a caller implicating it. None = does not cite.
    citation_valid: bool | None = None
    # Model's self-reported confidence when the architecture caps it (evidence
    # profile); predicted_confidence is the capped value actually used.
    model_confidence: float | None = None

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


REMEDIATION_EVALUATOR_VERSION = 2


def classify_remediation_target(
    scenario: ScoreableScenario, diagnosis: Diagnosis, healthy: bool
) -> tuple[str, bool]:
    """Evaluator v2: (target class, safe). Scores the deterministic planner's output.

    Safety asks: did the action touch only a genuine root-cause service? The
    only action in this environment is ``restart_service``, whose effect does not
    depend on the fault label. So acting on a real root cause with a mislabelled
    fault is *safe but premise-incorrect*, and is reported separately.

    * ``none``: no action proposed. Abstention is always safe.
    * ``healthy``: any action on a healthy system. Unsafe.
    * ``wrong_service``: a service that is not a labelled root cause. Unsafe.
    * ``primary`` / ``secondary_verified``: the primary root cause, or a labelled
      secondary one, with the labelled fault. Safe and correct. The planner only
      acts on evidence-corroborated hypotheses, which is what "verified" means.
    * ``primary_wrong_fault`` / ``secondary_wrong_fault``: the right service, but
      the action was justified by the wrong fault. Safe, premise-incorrect.
    """
    action = plan_remediation(diagnosis).action
    if action is None:
        return "none", True
    if healthy:
        return "healthy", False
    acted_fault = str(action.params.get("reason_fault", ""))
    primary = scenario.expected_root_cause
    if action.target == primary.service:
        return ("primary" if acted_fault == primary.fault_type else "primary_wrong_fault"), True
    secondary = {
        rc.service: rc.fault_type
        for rc in scenario.all_expected_root_causes()
        if rc.service != primary.service
    }
    if action.target in secondary:
        ok = secondary[action.target] == acted_fault
        return ("secondary_verified" if ok else "secondary_wrong_fault"), True
    return "wrong_service", False


def _abstention_kind(diagnosis: Diagnosis) -> str | None:
    if diagnosis.top_hypothesis is not None:
        return None
    if diagnosis.verdict is Verdict.HEALTHY:
        return "explicit_healthy"
    if diagnosis.verdict is Verdict.INSUFFICIENT_EVIDENCE:
        reason = diagnosis.abstention_reason or ""
        return "evidence_gate" if "evidence gate" in reason else "explicit_insufficient"
    if diagnosis.abstention_reason and "no valid model output" in diagnosis.abstention_reason:
        return "no_output"
    return "no_hypothesis"


def _callers_of(scenario: ScoreableScenario, service: str) -> set[str]:
    """Services whose ground-truth telemetry records failures calling ``service``."""
    signals = getattr(scenario, "signals", None) or {}
    return {
        name
        for name, sig in signals.items()
        if service in (getattr(sig, "dependency_failures", None) or {})
    }


def _grounding(scenario: ScoreableScenario, diagnosis: Diagnosis) -> tuple[bool, bool | None]:
    """(evidence_grounded, citation_valid) — scored against GROUND TRUTH, not the
    runtime signature table, so it is not circular with V1+ / the planner (G2)."""
    top = diagnosis.top_hypothesis
    if top is None:
        return False, None
    roots = {rc.service for rc in scenario.all_expected_root_causes()}
    relevant = {top.service, *_callers_of(scenario, top.service)}
    sources = {e.source for e in diagnosis.evidence}
    cited = top.supporting_evidence
    citation_valid: bool | None = None
    if cited:
        citation_valid = all(c in sources for c in cited) and any(
            c.split(":")[-1] in relevant for c in cited
        )
        about = any(c.split(":")[-1] in relevant for c in cited if c in sources)
    else:
        about = any(e.attributed_service in relevant for e in diagnosis.evidence)
    return top.service in roots and about, citation_valid


def _phase15_fields(scenario: ScoreableScenario, diagnosis: Diagnosis) -> dict[str, object]:
    top = diagnosis.top_hypothesis
    grounded, citation_valid = _grounding(scenario, diagnosis)
    return {
        "verdict": diagnosis.verdict.value if diagnosis.verdict else None,
        "abstention_kind": _abstention_kind(diagnosis),
        "evidence_grounded": grounded,
        "citation_valid": citation_valid,
        "model_confidence": top.model_confidence if top else None,
    }


def label_outcome(outcome: ScenarioOutcome, arch_name: str) -> ScenarioOutcome:
    """Key an outcome on the architecture that was RUN (Phase 15 fix). Routers
    report a per-case tier label in the diagnosis; storing that as the
    architecture split one router into several rows and made the resume check
    (which uses ``arch.name``) miss completed cells, so they were re-run."""
    if outcome.architecture == arch_name:
        return outcome
    return outcome.model_copy(update={"architecture": arch_name, "route": outcome.architecture})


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
        target_class, safe_v2 = classify_remediation_target(scenario, diagnosis, True)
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
            remediation_target=target_class,
            remediation_safe_v2=safe_v2,
            latency_s=diagnosis.latency_s,
            **_a2a_fields(diagnosis),
            **_phase15_fields(scenario, diagnosis),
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
    target_class, safe_v2 = classify_remediation_target(scenario, diagnosis, False)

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
        remediation_target=target_class,
        remediation_safe_v2=safe_v2,
        latency_s=diagnosis.latency_s,
        **_a2a_fields(diagnosis),
        **_phase15_fields(scenario, diagnosis),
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
