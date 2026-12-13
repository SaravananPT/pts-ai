"""Closed-loop autonomous resolution demo against the live simulation.

    python -m opspilot_ai.remediation --scenario payment-latency-cascade [--auto]

Injects the incident, detects it, requires approval, restarts the root-cause
service (which clears the in-memory fault), then verifies recovery.
"""

from __future__ import annotations

import argparse
import asyncio

from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.evaluation.harness import SimHarness
from opspilot_ai.evaluation.scenarios import load_scenario
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.knowledge.runbooks import default_runbooks
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.remediation.executor import DockerRestartExecutor
from opspilot_ai.remediation.pipeline import ApprovalPolicy, AutoApprove, ResolutionPipeline
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.schemas.remediation import ApprovalDecision, RemediationAction
from opspilot_ai.tools.telemetry import TelemetryTool
from opspilot_ai.tools.topology import default_topology
from opspilot_ai.verification.verifier import RecoveryVerifier


class InteractivePrompt:
    """Human-in-the-loop approval via the terminal."""

    async def decide(self, action: RemediationAction, incident_id: str) -> ApprovalDecision:
        print(
            f"\n  APPROVAL REQUIRED: {action.action_type} '{action.target}' "
            f"(risk={action.risk}, reversible={action.reversible})\n  reason: {action.reason}"
            f"\n  action_id={action.action_id} incident={incident_id}"
        )
        answer = input("  Approve this action? [y/N] ").strip().lower()
        return ApprovalDecision.bind(
            approved=answer == "y",
            action=action,
            incident_id=incident_id,
            approver="operator",
        )


async def run(scenario_id: str, auto: bool) -> int:
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.observability import configure_observability

    configure_observability(get_settings())
    topology = default_topology()
    telemetry = TelemetryTool(topology.endpoints())
    harness = SimHarness(topology)
    scenario = load_scenario(scenario_id)

    print(f"▶ setting up incident: {scenario.id}")
    harness.restart()
    if not harness.wait_healthy():
        print("!! services not healthy")
        return 1
    harness.clear_faults()
    harness.inject(scenario)
    harness.drive(scenario)

    async def settle() -> None:
        harness.wait_healthy()
        harness.drive(scenario)  # fresh post-fix traffic for verification

    approval: ApprovalPolicy = AutoApprove() if auto else InteractivePrompt()
    pipeline = ResolutionPipeline(
        detector=V1Deterministic(telemetry, topology),
        authorizer=ActionAuthorizer({"restart_service"}, topology.names()),
        executor=DockerRestartExecutor(frozenset(topology.names())),
        verifier=RecoveryVerifier(telemetry, min_requests=1, window_s=15.0, poll_interval_s=2.0),
        approval=approval,
        settle=settle,
        memory=IncidentMemory(),
        runbooks=default_runbooks(),
        watch_services=topology.names(),
    )

    report = await pipeline.resolve(Incident(incident_id=scenario.id, description=scenario.title))

    print("\n── resolution report ──")
    for event in report.audit:
        print(f"  [{event.step:>9}] {event.detail}")
    print(f"\n  RESOLVED: {report.resolved}")
    harness.clear_faults()
    return 0 if report.resolved else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot AI autonomous resolution demo.")
    parser.add_argument("--scenario", default="payment-latency-cascade")
    parser.add_argument("--auto", action="store_true", help="auto-approve (non-interactive)")
    args = parser.parse_args()
    return asyncio.run(run(args.scenario, args.auto))


if __name__ == "__main__":
    raise SystemExit(main())
