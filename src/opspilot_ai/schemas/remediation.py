"""Contracts for remediation, authorization, approval, and verification.

The flow these model: a diagnosis yields a proposed *action*; a deterministic
authorizer decides if it's *allowed*; a human *approves* it; an executor runs it;
a verifier confirms *recovery*. Every step is recorded for audit.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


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


class AuthorizationResult(BaseModel):
    """Outcome of the deterministic (non-LLM) authorization check."""

    allowed: bool
    reason: str


class ApprovalDecision(BaseModel):
    """A human's decision on a proposed action."""

    approved: bool
    approver: str = "operator"
    note: str = ""


class VerificationResult(BaseModel):
    """Whether the service recovered after remediation."""

    recovered: bool
    detail: str
    post_error_rate: float = 0.0
    post_avg_latency_s: float = 0.0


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
