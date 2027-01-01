"""Regression tests for defects found in the January 2027 remediation review.

Each test reproduces one way the approval, restart or recovery-check path could do
the wrong thing. All deterministic: no LLM, no Docker.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from opspilot_ai.api.app import create_app
from opspilot_ai.architectures.base import Architecture
from opspilot_ai.config.settings import Settings
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.remediation.executor import DockerRestartExecutor, ExecutionTimeoutError
from opspilot_ai.remediation.pipeline import ResolutionPipeline
from opspilot_ai.remediation.workflow import (
    APPROVAL_TTL,
    EXECUTION_LEASE,
    RemediationWorkflow,
    WorkflowError,
)
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.schemas.remediation import ApprovalDecision, RemediationAction, VerificationResult
from opspilot_ai.tools.telemetry import ServiceMetrics, TelemetryTool
from opspilot_ai.verification.verifier import RecoveryVerifier

ACTION = RemediationAction(action_type="restart_service", target="payment-service")


class _Exec:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, action: RemediationAction) -> str:
        self.calls += 1
        return f"restarted {action.target}"


class _Verifier:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    async def capture_baseline(self, service: str) -> Any:
        return None

    async def capture_baselines(self, services: list[str]) -> dict[str, Any]:
        return {}

    async def verify(
        self, service: str, *, baseline: Any = None, watch: dict[str, Any] | None = None
    ) -> VerificationResult:
        if self._error is not None:
            raise self._error
        return VerificationResult(recovered=True, outcome="recovered", detail="ok")


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2027, 1, 2, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _approved(
    tmp: Path, ex: _Exec, clock: _Clock, *, pre_check: Any = None, verifier: Any = None
) -> tuple[RemediationWorkflow, str]:
    wf = RemediationWorkflow(
        tmp / "rem.db",
        executor=ex,
        verifier=verifier or _Verifier(),
        watch_services=[],
        pre_check=pre_check,
        clock=clock,
    )
    p, _ = wf.propose(
        incident_id="INC-1",
        action=ACTION,
        diagnosis={},
        proposed_by="operator",
        idempotency_key=None,
    )
    wf.decide(p.proposal_id, approve=True, approver="approver")
    return wf, p.proposal_id


def _events(wf: RemediationWorkflow, pid: str) -> list[str]:
    return [e["event"] for e in wf.audit_trail(pid)]


# --- workflow -------------------------------------------------------------------
async def test_stalled_worker_cannot_restart_after_recovery_declared_it_never_ran(
    tmp_path: Path,
) -> None:
    ex, clock = _Exec(), _Clock()

    async def stall(_: RemediationAction) -> tuple[bool, str]:
        clock.now += EXECUTION_LEASE + timedelta(seconds=1)
        assert wf.recover_interrupted()["failed"] == [pid]
        return True, "still impaired"

    wf, pid = _approved(tmp_path, ex, clock, pre_check=stall)
    with pytest.raises(WorkflowError):
        await wf.execute(pid, actor="approver")
    assert ex.calls == 0
    assert wf.get(pid).state == "failed"
    assert "dispatched" not in _events(wf, pid)


async def test_approval_that_expires_during_pre_check_does_not_restart(tmp_path: Path) -> None:
    ex, clock = _Exec(), _Clock()

    async def slow(_: RemediationAction) -> tuple[bool, str]:
        clock.now += timedelta(seconds=3)
        return True, "still impaired"

    wf, pid = _approved(tmp_path, ex, clock, pre_check=slow)
    clock.now += APPROVAL_TTL - timedelta(seconds=1)
    p = await wf.execute(pid, actor="approver")
    assert ex.calls == 0
    assert p.state == "failed" and "expired" in str(p.result)


async def test_pre_check_failure_is_recorded_not_left_executing(tmp_path: Path) -> None:
    ex = _Exec()

    async def broken(_: RemediationAction) -> tuple[bool, str]:
        raise ValueError("malformed metrics")

    wf, pid = _approved(tmp_path, ex, _Clock(), pre_check=broken)
    p = await wf.execute(pid, actor="approver")
    assert p.state == "failed" and ex.calls == 0


async def test_verification_failure_keeps_the_restart_on_record(tmp_path: Path) -> None:
    ex = _Exec()
    wf, pid = _approved(tmp_path, ex, _Clock(), verifier=_Verifier(ValueError("bad metrics")))
    p = await wf.execute(pid, actor="approver")
    assert ex.calls == 1 and p.state == "executed"
    assert p.result is not None
    assert p.result["verification"]["outcome"] == "unverified"
    assert p.result["verification"]["recovered"] is False


def test_approval_without_an_audit_record_is_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wf = RemediationWorkflow(
        tmp_path / "rem.db",
        executor=_Exec(),
        verifier=_Verifier(),
        watch_services=[],
        clock=_Clock(),
    )
    p, _ = wf.propose(
        incident_id="INC-1",
        action=ACTION,
        diagnosis={},
        proposed_by="operator",
        idempotency_key=None,
    )

    def crash(*_: Any) -> None:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as m:
        m.setattr(wf, "_audit", crash)
        with pytest.raises(sqlite3.OperationalError):
            wf.decide(p.proposal_id, approve=True, approver="approver")
    assert wf.get(p.proposal_id).state == "proposed"


def test_empty_idempotency_key_means_no_key(tmp_path: Path) -> None:
    wf = RemediationWorkflow(
        tmp_path / "rem.db", executor=_Exec(), verifier=_Verifier(), watch_services=[]
    )
    ids = {
        wf.propose(
            incident_id="INC-1",
            action=ACTION,
            diagnosis={},
            proposed_by="operator",
            idempotency_key="",
        )[0].proposal_id
        for _ in range(2)
    }
    assert len(ids) == 2


def _approve_another(wf: RemediationWorkflow, target: str = "payment-service") -> str:
    p, _ = wf.propose(
        incident_id="INC-N",
        action=RemediationAction(action_type="restart_service", target=target),
        diagnosis={},
        proposed_by="operator",
        idempotency_key=None,
    )
    wf.decide(p.proposal_id, approve=True, approver="approver")
    return p.proposal_id


async def test_simultaneous_approved_requests_restart_once(tmp_path: Path) -> None:
    class _Slow(_Verifier):
        async def capture_baseline(self, service: str) -> Any:
            await asyncio.sleep(0.02)

    ex = _Exec()
    wf, first = _approved(tmp_path, ex, _Clock(), verifier=_Slow())
    ids = [first, *(_approve_another(wf) for _ in range(4)), _approve_another(wf, "order-service")]
    results = await asyncio.gather(
        *(wf.execute(i, actor="approver") for i in ids), return_exceptions=True
    )
    assert ex.calls == 1
    assert sum(isinstance(r, WorkflowError) for r in results) == 5


async def test_restart_cooldown_and_hourly_limit(tmp_path: Path) -> None:
    ex, clock = _Exec(), _Clock()
    wf, first = _approved(tmp_path, ex, clock)
    await wf.execute(first, actor="approver")

    again = _approve_another(wf)
    with pytest.raises(WorkflowError, match="let it settle"):
        await wf.execute(again, actor="approver")
    other = _approve_another(wf, "order-service")  # a different service is not blocked
    await wf.execute(other, actor="approver")

    clock.now += timedelta(minutes=10)
    await wf.execute(_approve_another(wf), actor="approver")
    clock.now += timedelta(minutes=11)
    with pytest.raises(WorkflowError, match="not fixing it"):
        await wf.execute(_approve_another(wf), actor="approver")
    clock.now += timedelta(hours=1)
    await wf.execute(_approve_another(wf), actor="approver")
    assert ex.calls == 4


async def test_a_worker_that_outlives_its_lease_does_not_restart(tmp_path: Path) -> None:
    clock, ex = _Clock(), _Exec()

    class _Stalls(_Verifier):
        async def capture_baseline(self, service: str) -> Any:
            clock.now += timedelta(seconds=301)

    wf, pid = _approved(tmp_path, ex, clock, verifier=_Stalls())
    with pytest.raises(WorkflowError, match="did not run"):
        await wf.execute(pid, actor="approver")
    assert ex.calls == 0
    assert wf.get(pid).state == "failed"


async def test_restart_timeout_is_recorded_as_unknown(tmp_path: Path) -> None:
    class _Hangs(_Exec):
        def execute(self, action: RemediationAction) -> str:
            raise ExecutionTimeoutError("no answer")

    wf, pid = _approved(tmp_path, _Hangs(), _Clock())
    assert (await wf.execute(pid, actor="approver")).state == "outcome_unknown"


# --- recovery verification --------------------------------------------------------
def _m(service: str, total: int, errors: int = 0, **kw: Any) -> ServiceMetrics:
    return ServiceMetrics(
        service=service,
        total_requests=total,
        error_requests=errors,
        latency_sum_s=total * 0.1,
        latency_count=total,
        avg_latency_s=0.1,
        **kw,
    )


class _Script:
    """Per-service metric snapshots; the last one repeats."""

    def __init__(
        self, scripts: dict[str, list[ServiceMetrics]], unhealthy: frozenset[str] = frozenset()
    ) -> None:
        self._s = scripts
        self._unhealthy = unhealthy

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        seq = self._s[service]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    async def health(self, service: str) -> dict[str, Any]:
        return {"status_code": 503 if service in self._unhealthy else 200}


async def test_restart_is_detected_even_when_new_traffic_exceeds_the_old_total() -> None:
    after = _m("a", 20, 10, start_time_s=200.0)
    r = await RecoveryVerifier(_Script({"a": [after]})).verify(
        "a", baseline=_m("a", 10, 10, start_time_s=100.0)
    )
    assert r.recovered is False
    assert r.post_error_rate == pytest.approx(0.5)


async def test_service_that_breaks_during_recheck_blocks_recovery() -> None:
    a_bad, a_ok = _m("a", 20, 10), _m("a", 40, 10)
    telemetry = _Script(
        {
            "t": [_m("t", 10)],
            "a": [a_bad, a_bad, a_ok],
            "b": [_m("b", 20), ServiceMetrics(service="b", reachable=False)],
        }
    )
    r = await RecoveryVerifier(telemetry, window_s=0.1, poll_interval_s=0.01).verify(
        "t", watch={"a": _m("a", 10), "b": _m("b", 10)}
    )
    assert r.outcome == "partial" and r.still_impaired == ["b"]


async def test_failed_health_check_counts_even_without_fresh_traffic() -> None:
    telemetry = _Script({"t": [_m("t", 10)], "a": [_m("a", 10)]}, unhealthy=frozenset({"a"}))
    r = await RecoveryVerifier(telemetry).verify("t", watch={"a": _m("a", 10)})
    assert r.outcome == "partial" and r.still_impaired == ["a"]


def test_metrics_parser_reads_start_time_and_skips_non_finite_samples() -> None:
    text = (
        'sim_http_requests_total{path="/checkout",status="500"} NaN\n'
        'sim_http_requests_total{path="/checkout",status="200"} 4\n'
        "process_start_time_seconds 1234.5\n"
    )
    m = TelemetryTool._parse_metrics("a", text)
    assert (m.total_requests, m.error_requests, m.start_time_s) == (4, 0, 1234.5)


# --- CLI pipeline -----------------------------------------------------------------
class _Detector(Architecture):
    name = "stub"

    async def investigate(self, incident: Incident) -> Diagnosis:
        return _diagnosis(incident.incident_id)


def _diagnosis(incident_id: str) -> Diagnosis:
    return Diagnosis(
        incident_id=incident_id,
        architecture="stub",
        hypotheses=[
            Hypothesis(
                service="payment-service", fault_type="error", confidence=0.9, rationale="errors"
            )
        ],
        evidence=[
            Evidence(
                source="metrics:payment-service",
                observation="errors",
                data=_m("payment-service", 100, 90).model_dump(),
            )
        ],
    )


class _SameApproval:
    """Returns one decision object for every request, as a replayed approval would be."""

    def __init__(self, ttl_seconds: float = 300.0) -> None:
        self._ttl = ttl_seconds
        self._decision: ApprovalDecision | None = None

    async def decide(self, action: RemediationAction, incident_id: str) -> ApprovalDecision:
        if self._decision is None:
            self._decision = ApprovalDecision.bind(
                approved=True,
                action=action,
                incident_id=incident_id,
                approver="human",
                ttl_seconds=self._ttl,
            )
        return self._decision


class _SlowBaseline(RecoveryVerifier):
    async def capture_baseline(self, service: str) -> ServiceMetrics:
        await asyncio.sleep(0.1)
        return await super().capture_baseline(service)


def _pipeline(
    approval: _SameApproval, calls: list[list[str]], verifier: type[RecoveryVerifier]
) -> ResolutionPipeline:
    def runner(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        return 0, "ok"

    return ResolutionPipeline(
        detector=_Detector(),
        authorizer=ActionAuthorizer({"restart_service"}, ["payment-service"]),
        executor=DockerRestartExecutor(frozenset({"payment-service"}), runner=runner),
        verifier=verifier(_Script({"payment-service": [_m("payment-service", 100)]})),
        approval=approval,
    )


async def test_one_approval_allows_one_restart() -> None:
    calls: list[list[str]] = []
    pipe = _pipeline(_SameApproval(), calls, RecoveryVerifier)
    first = await pipe.resolve(Incident(incident_id="I", description="x"))
    second = await pipe.resolve(Incident(incident_id="I", description="x"))
    assert first.executed is True and second.executed is False
    assert len(calls) == 1


async def test_pipeline_rechecks_expiry_just_before_the_restart() -> None:
    calls: list[list[str]] = []
    pipe = _pipeline(_SameApproval(ttl_seconds=0.05), calls, _SlowBaseline)
    report = await pipe.resolve(Incident(incident_id="I", description="x"))
    assert report.executed is False and calls == []


# --- HTTP API ---------------------------------------------------------------------
def _client(tmp: Path, ex: _Exec, *, operator: str | None, approver: str) -> TestClient:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        api_key=SecretStr(operator) if operator else None,
        approver_api_key=SecretStr(approver),
        remediation_execution_enabled=True,
        remediation_db=str(tmp / "api.db"),
    )
    wf = RemediationWorkflow(
        tmp / "api.db", executor=ex, verifier=_Verifier(), watch_services=["payment-service"]
    )
    return TestClient(
        create_app(settings, architecture_builder=lambda _name: _Detector(), workflow=wf)
    )


@pytest.mark.parametrize("operator", [None, "ap"])
def test_restart_needs_two_different_configured_keys(tmp_path: Path, operator: str | None) -> None:
    ex = _Exec()
    with _client(tmp_path, ex, operator=operator, approver="ap") as client:
        headers = {} if operator is None else {"X-API-Key": operator}
        body = {"incident_id": "INC-1", "description": "x", "architecture": "v1"}
        proposal = client.post("/remediation/proposals", json=body, headers=headers).json()
        pid = proposal["proposal"]["proposal_id"]
        url = f"/remediation/proposals/{pid}"
        approver = {"X-API-Key": "ap"}
        client.post(f"{url}/decision", json={"approve": True}, headers=approver)
        r = client.post(f"{url}/execute", headers=approver)
    assert r.status_code == 403
    assert ex.calls == 0


def test_proposal_names_the_exact_diagnosis_record(tmp_path: Path) -> None:
    with _client(tmp_path, _Exec(), operator="op", approver="ap") as client:
        h = {"X-API-Key": "op"}
        body = {"incident_id": "INC-A", "description": "x", "architecture": "v1"}
        created = client.post("/remediation/proposals", json=body, headers=h).json()
        client.post("/diagnose", json={**body, "incident_id": "INC-B"}, headers=h)
        record = client.get(f"/history/{created['record_id']}", headers=h).json()
    assert record["diagnosis"]["incident_id"] == "INC-A"
