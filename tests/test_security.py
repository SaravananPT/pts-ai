"""Safety: a hallucinated / injected diagnosis cannot cause an unauthorized action.

The deterministic authorizer is the boundary — even if an attacker influenced the
LLM (prompt injection via log/tool output) to name a destructive 'root cause',
the action never passes authorization or execution.
"""

from __future__ import annotations

from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionError
from opspilot_ai.remediation.pipeline import AutoApprove, ResolutionPipeline
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.schemas.remediation import RemediationAction
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.verification.verifier import RecoveryVerifier

ALLOWED_SERVICES = {"api-gateway", "order-service", "payment-service"}


class _CompromisedDetector:
    """Simulates an injected/hallucinated diagnosis naming a forbidden target."""

    name = "compromised"

    def __init__(self, service: str, fault: str = "error") -> None:
        self._service = service
        self._fault = fault

    async def investigate(self, _incident: Incident) -> Diagnosis:
        return Diagnosis(
            incident_id="t",
            architecture="compromised",
            # Evidence + high confidence so the diagnosis is *eligible* and genuinely
            # reaches the authorizer — proving the allow-list is the boundary, not
            # an upstream abstention.
            hypotheses=[
                Hypothesis(
                    service=self._service,
                    fault_type=self._fault,
                    confidence=0.99,
                    rationale="injected",
                )
            ],
            evidence=[Evidence(source="injected", observation="injected")],
        )


class _FakeTelemetry:
    async def fetch_metrics(self, _service: str) -> ServiceMetrics:
        return ServiceMetrics(service="x")


def _pipeline(detector: _CompromisedDetector) -> ResolutionPipeline:
    return ResolutionPipeline(
        detector=detector,
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED_SERVICES),
        executor=DockerRestartExecutor(frozenset(ALLOWED_SERVICES), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry()),
        approval=AutoApprove(),
    )


async def test_injected_target_is_blocked_at_authorization() -> None:
    # The LLM was tricked into blaming a production database.
    report = await _pipeline(_CompromisedDetector("prod-db")).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.authorized is False
    assert report.executed is False


async def test_injected_target_with_shell_payload_blocked() -> None:
    report = await _pipeline(_CompromisedDetector("payment-service; rm -rf /")).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.authorized is False
    assert report.executed is False


def test_executor_refuses_forbidden_action_type_directly() -> None:
    ex = DockerRestartExecutor(frozenset(ALLOWED_SERVICES), runner=lambda _a: (0, "ok"))
    try:
        ex.execute(RemediationAction(action_type="exec_shell", target="payment-service"))
    except ExecutionError:
        return
    raise AssertionError("executor must refuse non-restart action types")


def test_authorizer_is_allowlist_not_denylist() -> None:
    # Anything not explicitly allowed is denied (fail-closed).
    authz = ActionAuthorizer({"restart_service"}, ALLOWED_SERVICES)
    for action_type in ("delete_service", "scale_down", "drop_table", "curl_exfiltrate"):
        assert (
            authz.authorize(
                RemediationAction(action_type=action_type, target="payment-service")
            ).allowed
            is False
        )
