"""Tests for the resolution loop: authorize, plan, execute, verify, pipeline."""

from __future__ import annotations

import pytest

from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionError
from opspilot_ai.remediation.pipeline import AutoApprove, ResolutionPipeline
from opspilot_ai.remediation.planner import propose_action
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis, Incident
from opspilot_ai.schemas.remediation import ApprovalDecision, RemediationAction, RiskLevel
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.verification.verifier import RecoveryVerifier

ALLOWED = {"payment-service", "order-service", "api-gateway"}


# --- authorization ---------------------------------------------------------
def _action(
    action_type: str = "restart_service", target: str = "payment-service"
) -> RemediationAction:
    return RemediationAction(action_type=action_type, target=target)


def test_authorizer_allows_listed_action_and_target() -> None:
    authz = ActionAuthorizer({"restart_service"}, ALLOWED)
    assert authz.authorize(_action()).allowed is True


def test_authorizer_denies_unlisted_action() -> None:
    authz = ActionAuthorizer({"restart_service"}, ALLOWED)
    result = authz.authorize(_action(action_type="delete_database"))
    assert result.allowed is False
    assert "action_type" in result.reason


def test_authorizer_denies_unknown_target() -> None:
    authz = ActionAuthorizer({"restart_service"}, ALLOWED)
    assert authz.authorize(_action(target="prod-db")).allowed is False


def test_authorizer_denies_irreversible_high_risk() -> None:
    authz = ActionAuthorizer({"restart_service"}, ALLOWED)
    action = RemediationAction(
        action_type="restart_service",
        target="payment-service",
        risk=RiskLevel.HIGH,
        reversible=False,
    )
    assert authz.authorize(action).allowed is False


# --- planner ---------------------------------------------------------------
def test_planner_proposes_restart_for_fault() -> None:
    diag = Diagnosis(
        incident_id="t",
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(
                service="payment-service", fault_type="latency", confidence=0.8, rationale="x"
            )
        ],
    )
    action = propose_action(diag)
    assert action is not None
    assert action.action_type == "restart_service"
    assert action.target == "payment-service"
    assert action.reversible is True


def test_planner_returns_none_without_hypothesis() -> None:
    assert propose_action(Diagnosis(incident_id="t", architecture="v1")) is None


# --- executor --------------------------------------------------------------
def test_executor_runs_allowed_restart() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        return 0, "restarted"

    ex = DockerRestartExecutor(frozenset(ALLOWED), runner=runner)
    assert "payment-service" in ex.execute(_action())
    assert calls[0][-2:] == ["restart", "payment-service"]


def test_executor_refuses_non_allowed_target() -> None:
    ex = DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, ""))
    with pytest.raises(ExecutionError):
        ex.execute(_action(target="prod-db"))


def test_executor_raises_on_nonzero_exit() -> None:
    ex = DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (1, "boom"))
    with pytest.raises(ExecutionError, match="failed"):
        ex.execute(_action())


# --- verifier --------------------------------------------------------------
class _FakeTelemetry:
    def __init__(self, metrics: ServiceMetrics) -> None:
        self._m = metrics

    async def fetch_metrics(self, _service: str) -> ServiceMetrics:
        return self._m


async def test_verifier_confirms_recovery() -> None:
    healthy = ServiceMetrics(
        service="payment-service", total_requests=10, error_requests=0, avg_latency_s=0.05
    )
    result = await RecoveryVerifier(_FakeTelemetry(healthy)).verify("payment-service")
    assert result.recovered is True


async def test_verifier_detects_still_broken() -> None:
    broken = ServiceMetrics(
        service="payment-service", total_requests=10, error_requests=10, avg_latency_s=0.05
    )
    result = await RecoveryVerifier(_FakeTelemetry(broken)).verify("payment-service")
    assert result.recovered is False


# --- pipeline (end-to-end with fakes) --------------------------------------
class _FakeDetector:
    name = "fake"

    def __init__(self, diagnosis: Diagnosis) -> None:
        self._d = diagnosis

    async def investigate(self, _incident: Incident) -> Diagnosis:
        return self._d


def _diag(service: str = "payment-service", fault: str = "latency") -> Diagnosis:
    return Diagnosis(
        incident_id="t",
        architecture="fake",
        hypotheses=[Hypothesis(service=service, fault_type=fault, confidence=0.8, rationale="x")],
    )


async def test_pipeline_resolves_end_to_end() -> None:
    healthy = ServiceMetrics(
        service="payment-service", total_requests=10, error_requests=0, avg_latency_s=0.05
    )
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(_diag()),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry(healthy)),
        approval=AutoApprove(),
    )
    report = await pipeline.resolve(Incident(incident_id="t", description="d"))
    assert report.executed is True
    assert report.resolved is True
    assert [e.step for e in report.audit] == [
        "diagnose",
        "plan",
        "authorize",
        "approve",
        "execute",
        "verify",
    ]


async def test_pipeline_blocks_unauthorized_action() -> None:
    # Detector blames a service not on the allow-list -> authorizer vetoes.
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(_diag(service="prod-db")),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry(ServiceMetrics(service="x"))),
        approval=AutoApprove(),
    )
    report = await pipeline.resolve(Incident(incident_id="t", description="d"))
    assert report.authorized is False
    assert report.executed is False


class _DenyApproval:
    async def decide(self, _action: RemediationAction) -> ApprovalDecision:
        return ApprovalDecision(approved=False, approver="operator", note="no")


async def test_pipeline_halts_when_approval_denied() -> None:
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(_diag()),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry(ServiceMetrics(service="x"))),
        approval=_DenyApproval(),
    )
    report = await pipeline.resolve(Incident(incident_id="t", description="d"))
    assert report.approved is False
    assert report.executed is False
