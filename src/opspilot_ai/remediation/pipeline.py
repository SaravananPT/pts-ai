"""The closed-loop resolution pipeline.

    investigate -> propose -> AUTHORIZE (deterministic) -> APPROVE (human)
                -> execute -> settle -> verify recovery

Each stage can veto: an unauthorized action never reaches approval; an
unapproved action never reaches execution. Every stage is recorded for audit.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.knowledge.runbooks import RunbookLibrary
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionError
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.schemas.remediation import (
    ApprovalDecision,
    AuditEvent,
    RemediationAction,
    ResolutionReport,
)
from opspilot_ai.verification.verifier import RecoveryVerifier


class ApprovalPolicy(Protocol):
    """How a human (or stand-in) approves a proposed action.

    The decision must be *bound* to ``action`` and ``incident_id`` (see
    :meth:`ApprovalDecision.bind`) so the pipeline can prove the approval was for
    this action on this incident and has not expired (P0-4).
    """

    async def decide(self, action: RemediationAction, incident_id: str) -> ApprovalDecision: ...


class AutoApprove:
    """Non-interactive approval for tests/demos. Approves everything (bound)."""

    async def decide(self, action: RemediationAction, incident_id: str) -> ApprovalDecision:
        return ApprovalDecision.bind(
            approved=True,
            action=action,
            incident_id=incident_id,
            approver="auto",
            note="auto-approved",
        )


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
        watch_services: list[str] | None = None,
    ) -> None:
        self._detector = detector
        self._authorizer = authorizer
        self._executor = executor
        self._verifier = verifier
        self._approval = approval
        self._settle = settle
        self._memory = memory
        self._runbooks = runbooks
        # Services whose state is also checked after remediation, so a partial
        # fix (or a restart of the wrong service) is not reported as recovery.
        self._watch_services = list(watch_services or [])
        self._used_decisions: set[str] = set()  # one approval authorizes one restart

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
            prior = self._memory.find_similar(top.service, top.fault_type, resolved_only=True)
            if prior:
                last = prior[0]
                audit.append(
                    AuditEvent(
                        step="recall",
                        detail=f"{len(prior)} similar VERIFIED-resolved past incident(s); last "
                        f"{last.incident_id} resolved={last.resolved} via "
                        f"{last.action_type} {last.action_target}",
                    )
                )

        plan = plan_remediation(diagnosis)
        action = plan.action
        if action is None:
            audit.append(AuditEvent(step="plan", detail=plan.reason))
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

        decision = await self._approval.decide(action, incident.incident_id)
        bound, why = self._binding_ok(decision, action, incident.incident_id)
        if bound and decision.decision_id in self._used_decisions:
            bound, why = False, "approval already used"
        report.approved = decision.approved and bound
        detail = f"{report.approved} by {decision.approver}"
        if decision.approved and not bound:
            detail += f" (rejected: {why})"
        audit.append(AuditEvent(step="approve", detail=detail))
        if not report.approved:
            return report
        self._used_decisions.add(decision.decision_id)

        # Snapshot the target's counters BEFORE remediation so recovery is judged
        # on genuinely fresh post-remediation traffic, not cumulative history (P11-3).
        baseline = await self._verifier.capture_baseline(action.target)
        watch = await self._verifier.capture_baselines(
            [s for s in self._watch_services if s != action.target]
        )

        # Taking the baselines takes time: the approval must still be valid NOW.
        bound, why = self._binding_ok(decision, action, incident.incident_id)
        if not bound:
            audit.append(AuditEvent(step="execute", detail=f"aborted: {why}"))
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

        verification = await self._verifier.verify(
            action.target, baseline=baseline, watch=watch or None
        )
        report.verification = verification
        audit.append(AuditEvent(step="verify", detail=verification.detail))
        return report

    @staticmethod
    def _binding_ok(
        decision: ApprovalDecision, action: RemediationAction, incident_id: str
    ) -> tuple[bool, str]:
        """Prove the approval authorizes *this* action/incident and is unexpired (P0-4)."""
        if decision.action_id != action.action_id:
            return False, "action_id mismatch"
        if decision.incident_id != incident_id:
            return False, "incident_id mismatch"
        if decision.expires_at is None:
            return False, "approval missing expiry"
        if datetime.now(UTC) >= decision.expires_at:
            return False, "approval expired"
        return True, "bound"
