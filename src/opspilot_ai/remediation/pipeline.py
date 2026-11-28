"""The closed-loop resolution pipeline.

    investigate -> propose -> AUTHORIZE (deterministic) -> APPROVE (human)
                -> execute -> settle -> verify recovery

Each stage can veto: an unauthorized action never reaches approval; an
unapproved action never reaches execution. Every stage is recorded for audit.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.knowledge.runbooks import RunbookLibrary
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionError
from opspilot_ai.remediation.planner import propose_action
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.schemas.remediation import (
    ApprovalDecision,
    AuditEvent,
    RemediationAction,
    ResolutionReport,
)
from opspilot_ai.verification.verifier import RecoveryVerifier


class ApprovalPolicy(Protocol):
    """How a human (or stand-in) approves a proposed action."""

    async def decide(self, action: RemediationAction) -> ApprovalDecision: ...


class AutoApprove:
    """Non-interactive approval for tests/demos. Approves everything."""

    async def decide(self, action: RemediationAction) -> ApprovalDecision:
        return ApprovalDecision(approved=True, approver="auto", note="auto-approved")


# Optional hook run after execution, before verification (e.g. drive traffic).
SettleHook = Callable[[], Awaitable[None]]


class ResolutionPipeline:
    def __init__(
        self,
        detector: Architecture,
        authorizer: ActionAuthorizer,
        executor: DockerRestartExecutor,
        verifier: RecoveryVerifier,
        approval: ApprovalPolicy,
        *,
        settle: SettleHook | None = None,
        memory: IncidentMemory | None = None,
        runbooks: RunbookLibrary | None = None,
    ) -> None:
        self._detector = detector
        self._authorizer = authorizer
        self._executor = executor
        self._verifier = verifier
        self._approval = approval
        self._settle = settle
        self._memory = memory
        self._runbooks = runbooks

    async def resolve(self, incident: Incident) -> ResolutionReport:
        report = await self._resolve_inner(incident)
        if self._memory is not None:
            self._memory.record(report)
        return report

    async def _resolve_inner(self, incident: Incident) -> ResolutionReport:
        report = ResolutionReport(incident_id=incident.incident_id)
        audit = report.audit

        diagnosis = await self._detector.investigate(incident)
        top = diagnosis.top_hypothesis
        report.diagnosed_service = top.service if top else None
        report.diagnosed_fault = top.fault_type if top else None
        audit.append(
            AuditEvent(
                step="diagnose", detail=f"{report.diagnosed_service}/{report.diagnosed_fault}"
            )
        )

        if self._runbooks is not None and top is not None:
            rb = self._runbooks.retrieve(top.fault_type, f"{top.service} {top.rationale}")
            if rb is not None:
                audit.append(
                    AuditEvent(
                        step="runbook", detail=f"{rb.id}: {rb.title} ({len(rb.steps)} steps)"
                    )
                )

        if self._memory is not None and top is not None:
            prior = self._memory.find_similar(top.service, top.fault_type)
            if prior:
                last = prior[0]
                audit.append(
                    AuditEvent(
                        step="recall",
                        detail=f"{len(prior)} similar past incident(s); last "
                        f"{last.incident_id} resolved={last.resolved} via "
                        f"{last.action_type} {last.action_target}",
                    )
                )

        action = propose_action(diagnosis)
        if action is None:
            audit.append(AuditEvent(step="plan", detail="no actionable hypothesis"))
            return report
        report.action = action
        audit.append(
            AuditEvent(
                step="plan", detail=f"{action.action_type} {action.target} (risk={action.risk})"
            )
        )

        authz = self._authorizer.authorize(action)
        report.authorized = authz.allowed
        audit.append(AuditEvent(step="authorize", detail=f"{authz.allowed}: {authz.reason}"))
        if not authz.allowed:
            return report

        decision = await self._approval.decide(action)
        report.approved = decision.approved
        audit.append(
            AuditEvent(step="approve", detail=f"{decision.approved} by {decision.approver}")
        )
        if not decision.approved:
            return report

        try:
            result = self._executor.execute(action)
            report.executed = True
            audit.append(AuditEvent(step="execute", detail=result))
        except ExecutionError as exc:
            audit.append(AuditEvent(step="execute", detail=f"failed: {exc}"))
            return report

        if self._settle is not None:
            await self._settle()

        verification = await self._verifier.verify(action.target)
        report.verification = verification
        audit.append(AuditEvent(step="verify", detail=verification.detail))
        return report
