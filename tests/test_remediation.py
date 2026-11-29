"""Tests for the resolution loop: authorize, plan, execute, verify, pipeline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionError
from opspilot_ai.remediation.pipeline import AutoApprove, ResolutionPipeline
from opspilot_ai.remediation.planner import plan_remediation, propose_action
from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus, Evidence, Hypothesis, Incident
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
def _corroborating_evidence(service: str, fault: str) -> Evidence:
    """Metric evidence that deterministically supports `fault` at `service` (P11-4)."""
    m = ServiceMetrics(service=service, total_requests=100, reachable=fault != "crash")
    if fault == "error":
        m.error_requests = 90
    elif fault == "latency":
        m.avg_latency_s = 3.0
    return Evidence(
        source=f"metrics:{service}", observation=f"{service} anomaly", data=m.model_dump()
    )


def _eligible_diag(
    service: str = "payment-service", fault: str = "latency", confidence: float = 0.8
) -> Diagnosis:
    return Diagnosis(
        incident_id="t",
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(service=service, fault_type=fault, confidence=confidence, rationale="x")
        ],
        evidence=[_corroborating_evidence(service, fault)],
    )


def test_planner_proposes_restart_for_fault() -> None:
    action = propose_action(_eligible_diag())
    assert action is not None
    assert action.action_type == "restart_service"
    assert action.target == "payment-service"
    assert action.reversible is True


def test_planner_returns_none_without_hypothesis() -> None:
    assert propose_action(Diagnosis(incident_id="t", architecture="v1")) is None


def test_planner_abstains_without_evidence() -> None:
    diag = _eligible_diag()
    diag.evidence = []
    plan = plan_remediation(diag)
    assert plan.action is None
    assert "evidence" in plan.reason


def test_planner_abstains_below_min_confidence() -> None:
    plan = plan_remediation(_eligible_diag(confidence=0.4))
    assert plan.action is None
    assert "confidence" in plan.reason


def test_planner_abstains_on_unsupported_fault() -> None:
    # An unknown fault must NOT silently default to a MEDIUM-risk restart.
    plan = plan_remediation(_eligible_diag(fault="gremlins"))
    assert plan.action is None
    assert "unsupported" in plan.reason


def test_planner_abstains_on_rejected_diagnosis() -> None:
    diag = _eligible_diag()
    diag.status = DiagnosisStatus.REJECTED
    plan = plan_remediation(diag)
    assert plan.action is None
    assert "status" in plan.reason


def test_eligible_diag_is_unvalidated_by_default() -> None:
    # P11-4: V1-V3 produce UNVALIDATED diagnoses (not auto-validated).
    assert _eligible_diag().status is DiagnosisStatus.UNVALIDATED


def test_planner_abstains_on_confidence_without_corroborating_evidence() -> None:
    # P11-4: high confidence but the evidence does NOT support the claim => abstain.
    # The service's metrics are healthy, contradicting the 'error' hypothesis.
    healthy = ServiceMetrics(service="payment-service", total_requests=100, error_requests=0)
    diag = Diagnosis(
        incident_id="t",
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(
                service="payment-service", fault_type="error", confidence=0.99, rationale="x"
            )
        ],
        evidence=[
            Evidence(source="metrics:payment-service", observation="ok", data=healthy.model_dump())
        ],
    )
    plan = plan_remediation(diag)
    assert plan.action is None
    assert "corroborate" in plan.reason


def test_corroboration_uses_exact_service_provenance_not_substring() -> None:
    # P12-3: 'order-service' is a substring of 'reorder-service' and also appears
    # in a cascade note on another service's evidence. Only evidence EXACTLY about
    # order-service may corroborate it — substring matching would wrongly accept
    # the error metrics that actually belong to reorder-service.
    error_on_reorder = ServiceMetrics(
        service="reorder-service", total_requests=100, error_requests=95
    )
    cascade_note = ServiceMetrics(service="api-gateway", total_requests=100, error_requests=0)
    diag = Diagnosis(
        incident_id="t",
        architecture="v1_deterministic",
        hypotheses=[
            Hypothesis(service="order-service", fault_type="error", confidence=0.99, rationale="x")
        ],
        evidence=[
            # Belongs to reorder-service — must NOT corroborate order-service.
            Evidence(
                source="metrics:reorder-service",
                service="reorder-service",
                observation="order-service downstream mentioned",
                data=error_on_reorder.model_dump(),
            ),
            # api-gateway evidence whose text names order-service (cascade) — also no.
            Evidence(
                source="metrics:api-gateway",
                service="api-gateway",
                observation="dependency call to order-service failed",
                data=cascade_note.model_dump(),
            ),
        ],
    )
    plan = plan_remediation(diag)
    assert plan.action is None
    assert "corroborate" in plan.reason

    # Add evidence EXACTLY about order-service that supports the error fault => eligible.
    diag.evidence.append(_corroborating_evidence("order-service", "error"))
    assert plan_remediation(diag).action is not None


def test_planner_corroborates_memory_via_log_signature() -> None:
    # P11-4: metrics can't prove 'memory'; a known log signature can.
    diag = Diagnosis(
        incident_id="t",
        architecture="x",
        hypotheses=[
            Hypothesis(service="order-service", fault_type="memory", confidence=0.9, rationale="x")
        ],
        evidence=[
            Evidence(
                source="logs:order-service",
                observation="OOMKilled: container exceeded memory limit",
                data={"logs": ["OOMKilled: container exceeded memory limit"]},
            )
        ],
    )
    assert plan_remediation(diag).action is not None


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


async def test_verifier_rejects_unreachable_service() -> None:
    # P0-1: an unreachable service has zero telemetry (error_rate/latency = 0),
    # which must NOT be mistaken for healthy.
    down = ServiceMetrics(service="payment-service", reachable=False)
    result = await RecoveryVerifier(_FakeTelemetry(down)).verify("payment-service")
    assert result.recovered is False
    assert "unreachable" in result.detail


async def test_verifier_rejects_zero_fresh_traffic() -> None:
    # P0-1: reachable but no post-remediation requests => cannot confirm recovery.
    quiet = ServiceMetrics(service="payment-service", total_requests=0)
    result = await RecoveryVerifier(_FakeTelemetry(quiet)).verify("payment-service")
    assert result.recovered is False
    assert "fresh traffic" in result.detail.lower()


class _GrowingTelemetry:
    """Returns `pre` on the first fetch (the baseline) and `post` afterwards —
    simulating fresh post-remediation traffic for baseline-delta checks (P11-3)."""

    def __init__(self, pre: ServiceMetrics, post: ServiceMetrics) -> None:
        self._pre, self._post, self._calls = pre, post, 0

    async def fetch_metrics(self, _service: str) -> ServiceMetrics:
        self._calls += 1
        return self._pre if self._calls == 1 else self._post


async def test_verifier_requires_fresh_delta_not_cumulative() -> None:
    # P11-3: ample PRE-remediation traffic but ZERO new requests after the fix
    # must NOT read as recovered (cumulative counters are not fresh traffic).
    pre = ServiceMetrics(service="payment-service", total_requests=500, error_requests=0)
    stale = ServiceMetrics(service="payment-service", total_requests=500, error_requests=0)
    verifier = RecoveryVerifier(_GrowingTelemetry(pre, stale), min_requests=5)
    baseline = await verifier.capture_baseline("payment-service")  # consumes `pre`
    result = await verifier.verify("payment-service", baseline=baseline)
    assert result.recovered is False
    assert result.sample_requests == 0

    # Fresh healthy traffic since the baseline => recovered.
    post2 = ServiceMetrics(
        service="payment-service", total_requests=520, error_requests=0, avg_latency_s=0.05
    )
    v2 = RecoveryVerifier(_GrowingTelemetry(pre, post2), min_requests=5)
    base2 = await v2.capture_baseline("payment-service")
    ok = await v2.verify("payment-service", baseline=base2)
    assert ok.recovered is True
    assert ok.sample_requests == 20


async def test_verifier_counter_reset_after_restart_counts_fresh_traffic() -> None:
    # P12-1: the restart remediation ZEROES cumulative counters. The post-restart
    # counters are below the baseline, so a naive delta would be negative and read
    # as "no fresh traffic". Reset-aware logic must treat the post-restart counters
    # as the fresh window and confirm recovery.
    pre = ServiceMetrics(
        service="payment-service",
        total_requests=5000,
        error_requests=4500,  # was badly broken
        latency_count=5000,
        latency_sum_s=15000.0,
    )
    post_restart = ServiceMetrics(
        service="payment-service",
        total_requests=30,  # counters reset to 0, then 30 fresh healthy requests
        error_requests=0,
        avg_latency_s=0.04,
        latency_count=30,
        latency_sum_s=1.2,  # fresh avg 0.04s
    )
    verifier = RecoveryVerifier(_GrowingTelemetry(pre, post_restart), min_requests=5)
    baseline = await verifier.capture_baseline("payment-service")
    result = await verifier.verify("payment-service", baseline=baseline)
    assert result.recovered is True
    assert result.sample_requests == 30
    assert result.post_error_rate == 0.0
    assert result.post_avg_latency_s == pytest.approx(0.04)


async def test_verifier_uses_fresh_latency_delta_not_cumulative() -> None:
    # P12-1: a service that was slow before the fix but fast on fresh traffic must
    # be judged on the FRESH latency delta, not the cumulative average (which is
    # still dominated by the pre-remediation slow requests).
    pre = ServiceMetrics(
        service="payment-service",
        total_requests=1000,
        error_requests=0,
        latency_count=1000,
        latency_sum_s=5000.0,  # cumulative avg 5s — very slow history
    )
    post = ServiceMetrics(
        service="payment-service",
        total_requests=1010,
        error_requests=0,
        avg_latency_s=5000.05 / 1010,  # cumulative avg still ~5s
        latency_count=1010,
        latency_sum_s=5000.5,  # +0.5s over 10 fresh requests => 0.05s fresh avg
    )
    verifier = RecoveryVerifier(
        _GrowingTelemetry(pre, post), min_requests=5, latency_threshold_s=1.0
    )
    baseline = await verifier.capture_baseline("payment-service")
    result = await verifier.verify("payment-service", baseline=baseline)
    assert result.recovered is True
    assert result.post_avg_latency_s == pytest.approx(0.05, abs=0.01)


async def test_verifier_latency_unmeasured_without_fresh_traffic() -> None:
    # P12-1: no fresh completed request => latency is unmeasured (None internally),
    # never silently 0.0; recovery cannot be confirmed.
    pre = ServiceMetrics(service="payment-service", total_requests=100, latency_count=100)
    stale = ServiceMetrics(service="payment-service", total_requests=100, latency_count=100)
    verifier = RecoveryVerifier(_GrowingTelemetry(pre, stale), min_requests=1)
    baseline = await verifier.capture_baseline("payment-service")
    result = await verifier.verify("payment-service", baseline=baseline)
    assert result.recovered is False
    assert result.sample_requests == 0


async def test_verifier_rejects_failing_health_check() -> None:
    # P0-1: metrics within thresholds but the health endpoint reports unhealthy.
    class _UnhealthyTelemetry:
        async def fetch_metrics(self, _service: str) -> ServiceMetrics:
            return ServiceMetrics(service="payment-service", total_requests=10, avg_latency_s=0.05)

        async def health(self, _service: str) -> dict[str, object]:
            return {"status_code": 503}

    result = await RecoveryVerifier(_UnhealthyTelemetry()).verify("payment-service")
    assert result.recovered is False
    assert "health" in result.detail


async def test_verifier_bounded_window_eventually_recovers() -> None:
    # P0-1: polls within a bounded window; recovers once fresh healthy traffic appears.
    class _FlakyTelemetry:
        def __init__(self) -> None:
            self.calls = 0

        async def fetch_metrics(self, _service: str) -> ServiceMetrics:
            self.calls += 1
            if self.calls < 2:
                return ServiceMetrics(service="payment-service", total_requests=0)
            return ServiceMetrics(service="payment-service", total_requests=10, avg_latency_s=0.05)

    verifier = RecoveryVerifier(
        _FlakyTelemetry(), window_s=1.0, poll_interval_s=0.01, min_requests=1
    )
    result = await verifier.verify("payment-service")
    assert result.recovered is True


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
        evidence=[_corroborating_evidence(service, fault)],
    )


async def test_pipeline_resolves_end_to_end() -> None:
    pre = ServiceMetrics(service="payment-service", total_requests=50, error_requests=40)
    post = ServiceMetrics(
        service="payment-service", total_requests=70, error_requests=40, avg_latency_s=0.05
    )
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(_diag()),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_GrowingTelemetry(pre, post)),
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
    async def decide(self, action: RemediationAction, incident_id: str) -> ApprovalDecision:
        return ApprovalDecision.bind(
            approved=False, action=action, incident_id=incident_id, approver="operator", note="no"
        )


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


# --- approval binding (P0-4) ----------------------------------------------
class _ApprovalFor:
    """Returns a (possibly mismatched / expired) bound approval, for binding tests."""

    def __init__(self, decision: ApprovalDecision) -> None:
        self._decision = decision

    async def decide(self, _action: RemediationAction, _incident_id: str) -> ApprovalDecision:
        return self._decision


async def _run_with_approval(decision: ApprovalDecision) -> bool:
    healthy = ServiceMetrics(
        service="payment-service", total_requests=10, error_requests=0, avg_latency_s=0.05
    )
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(_diag()),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry(healthy)),
        approval=_ApprovalFor(decision),
    )
    report = await pipeline.resolve(Incident(incident_id="t", description="d"))
    return report.executed


async def test_pipeline_rejects_approval_for_different_action() -> None:
    other = RemediationAction(action_type="restart_service", target="order-service")
    decision = ApprovalDecision.bind(
        approved=True, action=other, incident_id="t", approver="mallory"
    )
    assert await _run_with_approval(decision) is False


async def test_pipeline_rejects_approval_for_different_incident() -> None:
    action = plan_remediation(_diag()).action
    assert action is not None
    decision = ApprovalDecision.bind(
        approved=True, action=action, incident_id="other-incident", approver="op"
    )
    assert await _run_with_approval(decision) is False


async def test_pipeline_rejects_expired_approval() -> None:
    action = plan_remediation(_diag()).action
    assert action is not None
    decision = ApprovalDecision(
        approved=True,
        approver="op",
        action_id=action.action_id,
        incident_id="t",
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    assert await _run_with_approval(decision) is False


async def test_pipeline_accepts_bound_unexpired_approval() -> None:
    action = plan_remediation(_diag()).action
    assert action is not None
    decision = ApprovalDecision.bind(approved=True, action=action, incident_id="t", approver="op")
    assert await _run_with_approval(decision) is True
