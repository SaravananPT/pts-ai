"""Incident, evidence, and diagnosis contracts shared by all architectures.

Every architecture (V1 deterministic ... V4 LangGraph) consumes an
:class:`Incident` and produces a :class:`Diagnosis`. Keeping these identical is
what makes the four-architecture benchmark a fair comparison.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class DiagnosisStatus(StrEnum):
    """Whether a diagnosis is trustworthy enough to act on.

    ``VALIDATED`` — a hypothesis was produced and no validation step rejected it
    (the default for architectures without a critic: V1-V3).
    ``REJECTED`` — a validation step (V4's critic) rejected the hypothesis and the
    bounded re-investigation budget was exhausted.
    ``INCONCLUSIVE`` — no actionable hypothesis was produced.

    Only ``VALIDATED`` diagnoses are eligible to drive an executable remediation
    (enforced deterministically in ``remediation.planner``).
    """

    VALIDATED = "validated"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"


class Incident(BaseModel):
    """The trigger an architecture is asked to investigate."""

    incident_id: str
    description: str
    severity: Severity = Severity.HIGH
    # Services known to be in scope at trigger time (e.g. from an alert).
    affected_services: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    """One piece of grounded evidence an architecture collected via a tool."""

    source: str = Field(
        description="Tool/service the evidence came from, e.g. 'metrics:order-service'."
    )
    observation: str
    # Free-form structured detail (parsed metrics, matched log lines, ...).
    data: dict[str, object] = Field(default_factory=dict)


class Hypothesis(BaseModel):
    """A candidate root cause, ranked by supporting evidence."""

    service: str
    fault_type: str = Field(
        description="Suspected fault category, e.g. latency/error/cpu/memory/crash."
    )
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    supporting_evidence: list[str] = Field(default_factory=list)


class Diagnosis(BaseModel):
    """The output contract every architecture must produce."""

    incident_id: str
    architecture: str = Field(
        description="Which architecture produced this, e.g. 'v1_deterministic'."
    )
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    recommended_remediation: str | None = None
    # Whether this diagnosis is trustworthy enough to act on. Defaults to
    # VALIDATED for architectures that have no explicit validation step (V1-V3);
    # V4's critic can downgrade it to REJECTED/INCONCLUSIVE.
    status: DiagnosisStatus = DiagnosisStatus.VALIDATED
    # Instrumentation for benchmarking (filled by the runner/clients).
    llm_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0

    @property
    def top_hypothesis(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None
