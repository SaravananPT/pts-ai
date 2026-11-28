"""Propose a remediation action from a diagnosis — deterministically.

No LLM here: mapping a known fault type to a safe first-response action is a
lookup, and deterministic code is cheaper, faster, and auditable. (Per the
project rule: don't use an LLM where deterministic logic suffices.)

Eligibility is strict and abstaining (P0-3): the planner emits an executable
action only when the diagnosis is trustworthy — validated (not critic-rejected),
confident enough, grounded in at least one piece of evidence, and naming a fault
we actually support. Any shortfall returns no action with a recorded reason, so
a weak or hallucinated diagnosis can never reach the authorize/approve/execute
gates.
"""

from __future__ import annotations

from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus
from opspilot_ai.schemas.remediation import RemediationAction, RemediationPlan, RiskLevel

# Fault type -> (risk of the restart response). Restart is our safe, reversible
# first response for every app-level fault in this environment. The keys are the
# ONLY supported faults — an unknown fault type is an abstention, not a MEDIUM
# default.
_FAULT_RISK = {
    "crash": RiskLevel.LOW,
    "error": RiskLevel.MEDIUM,
    "latency": RiskLevel.MEDIUM,
    "cpu": RiskLevel.MEDIUM,
    "memory": RiskLevel.MEDIUM,
}

# Minimum confidence for the top hypothesis to be eligible for an automated
# first response. Below this the planner abstains and defers to a human.
DEFAULT_MIN_CONFIDENCE = 0.6


def plan_remediation(
    diagnosis: Diagnosis, *, min_confidence: float = DEFAULT_MIN_CONFIDENCE
) -> RemediationPlan:
    """Decide, deterministically, whether a safe action is warranted.

    Returns a :class:`RemediationPlan`; ``plan.action`` is ``None`` (with a
    reason) whenever the diagnosis is not eligible to act on.
    """
    if diagnosis.status is not DiagnosisStatus.VALIDATED:
        return RemediationPlan(reason=f"abstained: diagnosis status is {diagnosis.status}")

    top = diagnosis.top_hypothesis
    if top is None:
        return RemediationPlan(reason="abstained: no hypothesis")

    if not diagnosis.evidence:
        return RemediationPlan(reason="abstained: no supporting evidence")

    if top.confidence < min_confidence:
        return RemediationPlan(
            reason=f"abstained: confidence {top.confidence:.2f} < {min_confidence:.2f}"
        )

    risk = _FAULT_RISK.get(top.fault_type)
    if risk is None:
        return RemediationPlan(reason=f"abstained: unsupported fault_type '{top.fault_type}'")

    action = RemediationAction(
        action_type="restart_service",
        target=top.service,
        params={"reason_fault": top.fault_type},
        risk=risk,
        reversible=True,
        rollback="Restart is idempotent; the service was already failing. "
        "If recovery fails, escalate to manual investigation.",
        reason=f"{top.fault_type} identified at {top.service}; restart as safe first response.",
    )
    return RemediationPlan(action=action, reason="eligible: validated, confident, evidenced")


def propose_action(
    diagnosis: Diagnosis, *, min_confidence: float = DEFAULT_MIN_CONFIDENCE
) -> RemediationAction | None:
    """Back-compat convenience: the eligible action, or ``None`` if the planner
    abstains. Prefer :func:`plan_remediation` when the abstention reason matters.
    """
    return plan_remediation(diagnosis, min_confidence=min_confidence).action
