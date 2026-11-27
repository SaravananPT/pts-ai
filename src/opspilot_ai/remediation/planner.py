"""Propose a remediation action from a diagnosis — deterministically.

No LLM here: mapping a known fault type to a safe first-response action is a
lookup, and deterministic code is cheaper, faster, and auditable. (Per the
project rule: don't use an LLM where deterministic logic suffices.)
"""

from __future__ import annotations

from opspilot_ai.schemas.incident import Diagnosis
from opspilot_ai.schemas.remediation import RemediationAction, RiskLevel

# Fault type -> (risk of the restart response). Restart is our safe, reversible
# first response for every app-level fault in this environment.
_FAULT_RISK = {
    "crash": RiskLevel.LOW,
    "error": RiskLevel.MEDIUM,
    "latency": RiskLevel.MEDIUM,
    "cpu": RiskLevel.MEDIUM,
    "memory": RiskLevel.MEDIUM,
}


def propose_action(diagnosis: Diagnosis) -> RemediationAction | None:
    """Map the top hypothesis to a restart action, or None if no hypothesis."""
    top = diagnosis.top_hypothesis
    if top is None or top.fault_type == "unknown":
        return None
    return RemediationAction(
        action_type="restart_service",
        target=top.service,
        params={"reason_fault": top.fault_type},
        risk=_FAULT_RISK.get(top.fault_type, RiskLevel.MEDIUM),
        reversible=True,
        rollback="Restart is idempotent; the service was already failing. "
        "If recovery fails, escalate to manual investigation.",
        reason=f"{top.fault_type} identified at {top.service}; restart as safe first response.",
    )
