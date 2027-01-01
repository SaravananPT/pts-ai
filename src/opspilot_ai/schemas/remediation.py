"""Contracts for remediation, authorization, approval, and verification.

The flow these model: a diagnosis yields a proposed *action*; a deterministic
authorizer decides if it's *allowed*; a human *approves* it; an executor runs it;
a verifier confirms *recovery*. Every step is recorded for audit.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field, computed_field


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RemediationAction(BaseModel):
    """A concrete, parameterized action proposed to resolve an incident."""

    action_type: str = Field(description="e.g. 'restart_service'.")
    target: str = Field(description="The service the action operates on.")
    params: dict[str, str] = Field(default_factory=dict)
    risk: RiskLevel = RiskLevel.MEDIUM
    reversible: bool = True
    rollback: str | None = None
    reason: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def action_id(self) -> str:
        """Immutable, content-derived identity for this action.

        A human approval is bound to this id (P0-4): the executor runs an action
        only if the approval's ``action_id`` matches, so a decision for one action
        can never authorize a different one. Derived from the action's content, so
        any mutation of type/target/params changes the id by construction.
        """
        payload = f"{self.action_type}|{self.target}|" + "|".join(
            f"{k}={self.params[k]}" for k in sorted(self.params)
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


class RemediationPlan(BaseModel):
    """Outcome of the deterministic remediation planner.

    ``action`` is ``None`` when the planner *abstains* — it is not eligible to
    act (unvalidated diagnosis, low confidence, no evidence, or an unsupported
    fault). ``reason`` always explains the decision for the audit trail.
    """

    action: RemediationAction | None = None
    reason: str = ""


class AuthorizationResult(BaseModel):
    """Outcome of the deterministic (non-LLM) authorization check."""

    allowed: bool
    reason: str


class ApprovalDecision(BaseModel):
    """A human's decision on a proposed action.

    The decision is *bound* (P0-4): it names the exact ``action_id`` and
    ``incident_id`` it authorizes and carries an ``expires_at`` deadline. The
    pipeline executes only if those match the action/incident in hand and the
    decision has not expired, and accepts each ``decision_id`` once — defeating
    replay and stale/cross-action approvals.
    """

    approved: bool
    approver: str = "operator"
    note: str = ""
    decision_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    # Binding: which action, which incident, until when. Empty/None means
    # "unbound" and the pipeline will refuse to execute on it.
    action_id: str = ""
    incident_id: str = ""
    expires_at: datetime | None = None

    @classmethod
    def bind(
        cls,
        *,
        approved: bool,
        action: RemediationAction,
        incident_id: str,
        approver: str,
        ttl_seconds: float = 300.0,
        note: str = "",
    ) -> ApprovalDecision:
        """Construct a decision bound to a specific action/incident with a TTL."""
        from datetime import timedelta

        return cls(
            approved=approved,
            approver=approver,
            note=note,
            action_id=action.action_id,
            incident_id=incident_id,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )


class VerificationResult(BaseModel):
    """Whether the service recovered after remediation.

    Recovery requires *positive* evidence, not the absence of bad metrics (P0-1):
    the service must be reachable, pass a health check, and show a minimum of
    fresh post-remediation traffic within thresholds. Zero telemetry is treated
    as "not verified", never as "healthy".
    """

    recovered: bool
    detail: str
    reachable: bool = False
    health_ok: bool = False
    sample_requests: int = 0
    post_error_rate: float = 0.0
    post_avg_latency_s: float = 0.0
    # Phase 15: system-level outcome, not just the restarted service.
    #   recovered      target recovered AND no watched service still impaired
    #   partial        target recovered, but another service is still impaired
    #                  (e.g. only one of two causes fixed, or the wrong service
    #                  was restarted while the real cause keeps failing)
    #   not_recovered  target reachable with fresh traffic but still unhealthy,
    #                  or unreachable / failing its health check
    #   unverified     insufficient fresh traffic to judge the target
    outcome: str = "unverified"
    still_impaired: list[str] = Field(default_factory=list)


class AuditEvent(BaseModel):
    """One recorded step in the resolution, for the audit trail."""

    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    step: str
    detail: str


class ResolutionReport(BaseModel):
    """End-to-end record of an attempted autonomous resolution."""

    incident_id: str
    diagnosed_service: str | None = None
    diagnosed_fault: str | None = None
    action: RemediationAction | None = None
    authorized: bool = False
    approved: bool = False
    executed: bool = False
    verification: VerificationResult | None = None
    audit: list[AuditEvent] = Field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return bool(self.executed and self.verification and self.verification.recovered)
