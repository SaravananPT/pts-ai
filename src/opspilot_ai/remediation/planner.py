"""Propose a remediation action from a diagnosis — deterministically.

No LLM here: mapping a known fault type to a safe first-response action is a
lookup, and deterministic code is cheaper, faster, and auditable. (Per the
project rule: don't use an LLM where deterministic logic suffices.)

Eligibility is strict and abstaining (P0-3, P11-4): the planner emits an
executable action only when the diagnosis is trustworthy — not REJECTED or
INCONCLUSIVE, confident enough, naming a fault we support, AND whose evidence
*deterministically corroborates* the hypothesis. A VALIDATED diagnosis was
approved by the critic; an UNVALIDATED one (V1-V3, or a critic-less/ malformed
V4 pass) must earn eligibility through evidence — never model confidence alone
(P11-4). Any shortfall returns no action with a recorded reason, so a weak or
hallucinated diagnosis can never reach the authorize/approve/execute gates.
"""

from __future__ import annotations

from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus, Evidence, Hypothesis
from opspilot_ai.schemas.remediation import RemediationAction, RemediationPlan, RiskLevel
from opspilot_ai.tools.signatures import classify_logs, metrics_support
from opspilot_ai.tools.telemetry import ServiceMetrics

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
    # Never act on a rejected or inconclusive diagnosis.
    if diagnosis.status in (DiagnosisStatus.REJECTED, DiagnosisStatus.INCONCLUSIVE):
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

    # P11-4: an UNVALIDATED diagnosis must be corroborated by deterministic
    # evidence — confidence alone never qualifies. A VALIDATED one was approved by
    # the critic, but we still require corroboration as defense in depth.
    if not evidence_corroborates(top, diagnosis.evidence):
        return RemediationPlan(
            reason=f"abstained: evidence does not corroborate {top.fault_type} at {top.service}"
        )

    action = RemediationAction(
        action_type="restart_service",
        target=top.service,
        params={"reason_fault": top.fault_type},
        risk=risk,
        reversible=True,
        rollback="Restart is a safe, reversible first response: the service was "
        "already failing, so re-applying it does not worsen the incident. Restart "
        "is NOT idempotent in the strict sense — it drops in-flight requests and "
        "resets process state — so it is chosen for safety, not idempotency. "
        "If recovery is not verified, escalate to manual investigation.",
        reason=f"{top.fault_type} identified at {top.service}; restart as safe first response.",
    )
    return RemediationPlan(
        action=action, reason=f"eligible: {diagnosis.status}, confident, evidence-corroborated"
    )


def evidence_corroborates(top: Hypothesis, evidence: list[Evidence]) -> bool:
    """Does the collected evidence for ``top.service`` deterministically support
    the claimed ``fault_type`` — via metrics (error/latency/crash) or a known log
    signature (memory/cpu and others)? (P11-4)

    Also the router's evidence-sufficiency gate (P11-9): a cheap prediction whose
    own evidence does not support it is escalated regardless of its confidence.

    Attribution is by EXACT structured provenance (P12-3): only evidence whose
    ``attributed_service`` equals ``top.service`` can corroborate it — never a
    substring match against free-text, which cross-attributes between services
    whose names overlap or appear in each other's cascade notes."""
    for ev in evidence:
        if ev.attributed_service != top.service:
            continue
        data = ev.data
        # Metric corroboration (reconstruct ServiceMetrics from the evidence data).
        if data and data.get("service") == top.service:
            try:
                metrics = ServiceMetrics.model_validate(data)
            except Exception:
                metrics = None
            if metrics is not None and metrics_support(top.fault_type, metrics):
                return True
        # Log-signature corroboration (log lines may be in data['logs'] or text).
        logs: list[str] = []
        raw_logs = data.get("logs") if data else None
        if isinstance(raw_logs, list):
            logs = [str(x) for x in raw_logs]
        if classify_logs([*logs, ev.observation]) == top.fault_type:
            return True
    return False


def propose_action(
    diagnosis: Diagnosis, *, min_confidence: float = DEFAULT_MIN_CONFIDENCE
) -> RemediationAction | None:
    """Back-compat convenience: the eligible action, or ``None`` if the planner
    abstains. Prefer :func:`plan_remediation` when the abstention reason matters.
    """
    return plan_remediation(diagnosis, min_confidence=min_confidence).action
