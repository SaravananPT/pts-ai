"""Incident, evidence, and diagnosis contracts shared by all architectures.

Every architecture (V1 deterministic ... V4 LangGraph) consumes an
:class:`Incident` and produces a :class:`Diagnosis`. Keeping these identical is
what makes the four-architecture benchmark a fair comparison.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class DiagnosisStatus(StrEnum):
    """Whether a diagnosis is trustworthy enough to act on.

    ``VALIDATED`` — a hypothesis was *explicitly approved* by a validation step
    (V4's critic returning a well-formed valid=True). This is NOT the default;
    it is earned.
    ``UNVALIDATED`` — a hypothesis was produced but no validation step approved it
    (the default for architectures without a critic: V1-V3, and for V4 when the
    critic did not run or returned malformed output — fail-closed, P11-2/P11-4).
    ``REJECTED`` — a validation step rejected the hypothesis and the bounded
    re-investigation budget was exhausted.
    ``INCONCLUSIVE`` — no actionable hypothesis was produced.

    Remediation eligibility (``remediation.planner``, deterministic): ``REJECTED``
    and ``INCONCLUSIVE`` are always refused. An ``UNVALIDATED`` diagnosis may act
    only if its evidence *deterministically corroborates* the hypothesis — never
    on model confidence alone (P11-4).
    """

    VALIDATED = "validated"
    UNVALIDATED = "unvalidated"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"


class Verdict(StrEnum):
    """What an architecture concluded about the system as a whole (Phase 15).

    ``INCIDENT`` — there is a fault and a root-cause hypothesis is offered.
    ``HEALTHY`` — the evidence shows no fault; the correct action is none.
    ``INSUFFICIENT_EVIDENCE`` — something may be wrong, but the evidence does not
    support a specific, attributable root cause (abstain, escalate to a human).

    ``None`` on a :class:`Diagnosis` means the architecture does not report an
    explicit verdict (every historical architecture), which keeps their recorded
    results reproducible.
    """

    INCIDENT = "incident"
    HEALTHY = "healthy"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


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
    # Exact structured provenance (P12-3): which service this evidence is ABOUT,
    # set at collection time. Corroboration matches on this, never on substring
    # containment of the service name in free text (where 'order' matches
    # 'order-service' AND 'reorder-service', and a cascade note about a downstream
    # wrongly attributes to it).
    service: str | None = None

    @property
    def attributed_service(self) -> str | None:
        """The service this evidence is exactly about, resolved from structured
        fields only: the explicit ``service``, else ``data['service']``, else the
        trailing segment of a ``kind:service`` / ``recollect:kind:service`` source.
        Returns ``None`` for non-service-scoped evidence (e.g. router notes)."""
        if self.service:
            return self.service
        data_service = self.data.get("service")
        if isinstance(data_service, str) and data_service:
            return data_service
        # Structured source convention: 'metrics:<svc>', 'logs:<svc>',
        # 'recollect:metrics:<svc>'. Only the known kinds carry a service tail.
        parts = self.source.split(":")
        if len(parts) >= 2 and parts[0] in ("metrics", "logs", "recollect"):
            return parts[-1]
        return None


class Hypothesis(BaseModel):
    """A candidate root cause, ranked by supporting evidence."""

    service: str
    fault_type: str = Field(
        description="Suspected fault category, e.g. latency/error/cpu/memory/crash."
    )
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    supporting_evidence: list[str] = Field(default_factory=list)
    # The model's self-reported confidence, kept for calibration analysis, when the
    # architecture replaces ``confidence`` with an evidence-capped value (Phase 15).
    # None for architectures that use the model's number directly.
    model_confidence: float | None = None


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
    # UNVALIDATED (P11-4): "validated" is earned by passing an explicit validation
    # step (V4's critic), not assumed for architectures that have none (V1-V3).
    status: DiagnosisStatus = DiagnosisStatus.UNVALIDATED
    # Explicit verdict + abstention (Phase 15). None = not reported (historical archs).
    verdict: Verdict | None = None
    abstention_reason: str | None = None
    # Set when the LLM was unavailable and only the free rules answered. Such an answer
    # is shown to a person and never turned into a restart proposal.
    degraded_reason: str | None = None
    # Other services that look broken on their own, not because of something they call.
    # More than one thing can fail at once; the top hypothesis names only one.
    also_check: list[str] = Field(default_factory=list)
    # Did code find the named fault type in the metrics or a known log line? Separate from
    # ``confidence``, which is a score and not a probability. None = not checked.
    cause_confirmed: bool | None = None
    # Deterministic evidence-validation notes recorded for the audit trail.
    validation_notes: list[str] = Field(default_factory=list)
    # Instrumentation for benchmarking (filled by the runner/clients).
    llm_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    # Distributed-A2A transport telemetry (V5 only; 0 for in-process architectures).
    # Lets the benchmark report A2A communication overhead and reliability.
    a2a_calls: int = 0
    a2a_failures: int = 0
    a2a_retries: int = 0
    a2a_timeouts: int = 0
    a2a_overhead_s: float = 0.0
    a2a_tasks_completed: int = 0
    # Phase 15 distributed trace + latency attribution (V5 only; empty for V4).
    # NOTE: a2a_overhead_s (above) is the legacy SUM of round trips INCLUDING
    # remote inference; kept unchanged for comparability with stored results.
    spans: list[dict[str, Any]] = Field(default_factory=list)
    a2a_timing: dict[str, float] = Field(default_factory=dict)

    @property
    def top_hypothesis(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None
