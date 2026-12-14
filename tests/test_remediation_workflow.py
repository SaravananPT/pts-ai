"""Phase 15: durable remediation workflow + its HTTP surface (deterministic, no LLM).

Security and reliability properties: idempotency, single execution under
concurrency, separation of duties, expiry, pre-execution check, binding to the
stored action, restart durability, audit trail, role-based API access.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from opspilot_ai.api.app import create_app
from opspilot_ai.config.settings import Settings
from opspilot_ai.remediation.workflow import (
    APPROVAL_TTL,
    PROPOSAL_TTL,
    RemediationWorkflow,
    WorkflowError,
)
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.schemas.remediation import RemediationAction, VerificationResult


class _Exec:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self._fail = fail
        self._lock = threading.Lock()

    def execute(self, action: RemediationAction) -> str:
        with self._lock:
            self.calls.append(action.action_id)
        if self._fail:
            raise RuntimeError("docker unavailable")
        return f"restarted {action.target}"


class _Verifier:
    async def capture_baseline(self, service: str) -> Any:
        return None

    async def capture_baselines(self, services: list[str]) -> dict[str, Any]:
        return {}

    async def verify(
        self, service: str, *, baseline: Any = None, watch: dict[str, Any] | None = None
    ) -> VerificationResult:
        return VerificationResult(recovered=True, outcome="recovered", detail=f"{service} ok")


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 14, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


ACTION = RemediationAction(action_type="restart_service", target="payment-service")


def _wf(
    tmp: Path,
    *,
    executor: _Exec | None = None,
    clock: _Clock | None = None,
    pre_check: Any = None,
) -> RemediationWorkflow:
    return RemediationWorkflow(
        tmp / "rem.db",
        executor=executor or _Exec(),
        verifier=_Verifier(),
        watch_services=["payment-service", "order-service"],
        pre_check=pre_check,
        clock=clock or _Clock(),
    )


def _propose(wf: RemediationWorkflow, key: str | None = "k1", incident: str = "INC-1") -> str:
    p, _ = wf.propose(
        incident_id=incident,
        action=ACTION,
        diagnosis={"x": 1},
        proposed_by="operator",
        idempotency_key=key,
    )
    return p.proposal_id


# --- workflow -------------------------------------------------------------------
def test_idempotent_proposal(tmp_path: Path) -> None:
    wf = _wf(tmp_path)
    a = _propose(wf)
    b, created = wf.propose(
        incident_id="INC-1",
        action=ACTION,
        diagnosis={},
        proposed_by="operator",
        idempotency_key="k1",
    )
    assert b.proposal_id == a and created is False
    with pytest.raises(WorkflowError) as exc:
        _propose(wf, key="k1", incident="INC-2")
    assert exc.value.status == 422


def test_concurrent_same_key_creates_one_proposal(tmp_path: Path) -> None:
    wf = _wf(tmp_path)
    ids: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        pid = _propose(wf, key="race")
        with lock:
            ids.append(pid)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 1


def test_separation_of_duties(tmp_path: Path) -> None:
    wf = _wf(tmp_path)
    pid = _propose(wf)
    with pytest.raises(WorkflowError) as exc:
        wf.decide(pid, approve=True, approver="operator")
    assert exc.value.status == 403


def test_rejected_cannot_execute(tmp_path: Path) -> None:
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    wf.decide(pid, approve=False, approver="approver", note="not now")
    with pytest.raises(WorkflowError):
        asyncio.run(wf.execute(pid, actor="approver"))
    assert ex.calls == []


def test_unapproved_cannot_execute(tmp_path: Path) -> None:
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    with pytest.raises(WorkflowError):
        asyncio.run(wf.execute(pid, actor="approver"))
    assert ex.calls == []


def test_execute_once_then_duplicate_refused(tmp_path: Path) -> None:
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    p = asyncio.run(wf.execute(pid, actor="approver"))
    assert p.state == "executed"
    assert p.result is not None and p.result["verification"]["outcome"] == "recovered"
    again = asyncio.run(wf.execute(pid, actor="approver"))  # e.g. lost response, retried
    assert again.replayed and again.state == "executed" and again.result == p.result
    assert ex.calls == [ACTION.action_id]  # the STORED action, exactly once


def test_concurrent_execute_runs_exactly_once(tmp_path: Path) -> None:
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            res = asyncio.run(wf.execute(pid, actor="approver"))
            r = "replayed" if res.replayed else "ok"
        except WorkflowError:
            r = "conflict"
        with lock:
            outcomes.append(r)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("ok") == 1 and len(ex.calls) == 1


def test_proposal_and_approval_expire(tmp_path: Path) -> None:
    clock = _Clock()
    wf = _wf(tmp_path, clock=clock)
    pid = _propose(wf)
    clock.now += PROPOSAL_TTL + timedelta(seconds=1)
    assert wf.get(pid).state == "expired"
    with pytest.raises(WorkflowError):
        wf.decide(pid, approve=True, approver="approver")

    pid2 = _propose(wf, key="k2")
    wf.decide(pid2, approve=True, approver="approver")
    clock.now += APPROVAL_TTL + timedelta(seconds=1)
    with pytest.raises(WorkflowError):
        asyncio.run(wf.execute(pid2, actor="approver"))


def test_pre_check_aborts_when_target_recovered(tmp_path: Path) -> None:
    async def no_longer_needed(action: RemediationAction) -> tuple[bool, str]:
        return False, "pre-check: payment-service no longer impaired"

    ex = _Exec()
    wf = _wf(tmp_path, executor=ex, pre_check=no_longer_needed)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    p = asyncio.run(wf.execute(pid, actor="approver"))
    assert p.state == "failed" and p.result is not None and "aborted" in p.result
    assert ex.calls == []


def test_executor_failure_recorded_not_retried(tmp_path: Path) -> None:
    ex = _Exec(fail=True)
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    p = asyncio.run(wf.execute(pid, actor="approver"))
    assert p.state == "failed" and p.result == {"error": "RuntimeError"}
    again = asyncio.run(wf.execute(pid, actor="approver"))  # NOT retried: stored outcome
    assert again.replayed and again.state == "failed"
    assert len(ex.calls) == 1


def test_state_survives_restart(tmp_path: Path) -> None:
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    asyncio.run(wf.execute(pid, actor="approver"))
    restarted = _wf(tmp_path, executor=ex)  # new process, same database file
    assert restarted.get(pid).state == "executed"
    assert asyncio.run(restarted.execute(pid, actor="approver")).replayed
    assert len(ex.calls) == 1
    events = [e["event"] for e in restarted.audit_trail(pid)]
    assert events == [
        "proposed",
        "approved",
        "executing",
        "dispatched",
        "executed",
        "execute_replayed",
    ]


async def test_telemetry_pre_check() -> None:
    from opspilot_ai.remediation.workflow import telemetry_pre_check
    from opspilot_ai.tools.telemetry import ServiceMetrics

    class _T:
        def __init__(self, m: ServiceMetrics) -> None:
            self.m = m

        async def fetch_metrics(self, _s: str) -> ServiceMetrics:
            return self.m

    sick = ServiceMetrics(service="payment-service", total_requests=100, error_requests=50)
    fine = ServiceMetrics(service="payment-service", total_requests=100, avg_latency_s=0.05)
    assert (await telemetry_pre_check(_T(sick))(ACTION))[0] is True
    assert (await telemetry_pre_check(_T(fine))(ACTION))[0] is False


# --- HTTP surface ------------------------------------------------------------------
class _Stub:
    name = "stub"

    def __init__(self) -> None:
        self.calls = 0

    async def investigate(self, incident: Incident) -> Diagnosis:
        self.calls += 1
        return Diagnosis(
            incident_id=incident.incident_id,
            architecture="stub",
            hypotheses=[
                Hypothesis(
                    service="payment-service", fault_type="latency", confidence=0.9, rationale="x"
                )
            ],
            evidence=[
                Evidence(
                    source="metrics:payment-service",
                    observation="slow",
                    data={
                        "service": "payment-service",
                        "reachable": True,
                        "total_requests": 100,
                        "error_requests": 0,
                        "avg_latency_s": 3.0,
                        "dependency_failures": {},
                    },
                )
            ],
        )


OP, APPROVER = {"X-API-Key": "op-key"}, {"X-API-Key": "approver-key"}
BODY = {"incident_id": "INC-9", "description": "slow checkout", "architecture": "v1"}


def _client(tmp: Path, *, execution: bool = False) -> tuple[TestClient, _Stub, _Exec]:
    stub, ex = _Stub(), _Exec()
    settings = Settings(
        api_key=SecretStr("op-key"),
        approver_api_key=SecretStr("approver-key"),
        remediation_execution_enabled=execution,
    )
    app = create_app(settings, architecture_builder=lambda _n: stub, workflow=_wf(tmp, executor=ex))
    return TestClient(app), stub, ex


def test_api_full_flow_with_roles(tmp_path: Path) -> None:
    c, stub, ex = _client(tmp_path, execution=True)
    r = c.post("/remediation/proposals", json=BODY, headers=OP | {"Idempotency-Key": "abc"})
    assert r.status_code == 201
    pid = r.json()["proposal"]["proposal_id"]
    # Retry: same proposal, diagnosis NOT re-run.
    r2 = c.post("/remediation/proposals", json=BODY, headers=OP | {"Idempotency-Key": "abc"})
    assert r2.status_code == 200 and r2.json()["proposal"]["proposal_id"] == pid
    assert stub.calls == 1
    # Operator cannot approve or execute.
    assert (
        c.post(
            f"/remediation/proposals/{pid}/decision", json={"approve": True}, headers=OP
        ).status_code
        == 403
    )
    assert c.post(f"/remediation/proposals/{pid}/execute", headers=OP).status_code == 403
    assert (
        c.post(
            f"/remediation/proposals/{pid}/decision", json={"approve": True}, headers=APPROVER
        ).status_code
        == 200
    )
    r3 = c.post(f"/remediation/proposals/{pid}/execute", headers=APPROVER)
    assert r3.status_code == 200 and r3.json()["proposal"]["state"] == "executed"
    again = c.post(f"/remediation/proposals/{pid}/execute", headers=APPROVER)
    assert again.status_code == 200 and again.json()["proposal"]["replayed"] is True
    assert len(ex.calls) == 1
    audit = c.get(f"/remediation/proposals/{pid}", headers=OP).json()["audit"]
    assert [e["event"] for e in audit] == [
        "proposed",
        "approved",
        "executing",
        "dispatched",
        "executed",
        "execute_replayed",
    ]


def test_api_execution_disabled_by_default(tmp_path: Path) -> None:
    c, _, ex = _client(tmp_path)
    pid = c.post("/remediation/proposals", json=BODY, headers=OP).json()["proposal"]["proposal_id"]
    c.post(f"/remediation/proposals/{pid}/decision", json={"approve": True}, headers=APPROVER)
    assert c.post(f"/remediation/proposals/{pid}/execute", headers=APPROVER).status_code == 403
    assert ex.calls == []


def test_api_rejects_missing_or_wrong_keys(tmp_path: Path) -> None:
    c, _, _ = _client(tmp_path)
    assert c.post("/remediation/proposals", json=BODY).status_code == 401
    assert (
        c.post("/remediation/proposals", json=BODY, headers={"X-API-Key": "nope"}).status_code
        == 401
    )
    assert c.post("/diagnose", json=BODY, headers={"X-API-Key": "nope"}).status_code == 401


def test_api_no_approver_key_means_nobody_can_approve(tmp_path: Path) -> None:
    settings = Settings(api_key=SecretStr("op-key"))
    app = create_app(settings, architecture_builder=lambda _n: _Stub(), workflow=_wf(tmp_path))
    c = TestClient(app)
    pid = c.post("/remediation/proposals", json=BODY, headers=OP).json()["proposal"]["proposal_id"]
    r = c.post(f"/remediation/proposals/{pid}/decision", json={"approve": True}, headers=OP)
    assert r.status_code == 403


def test_scenarios_hide_ground_truth_by_default(tmp_path: Path) -> None:
    c, _, _ = _client(tmp_path)
    rows = c.get("/scenarios", headers=OP).json()
    assert rows and all("expected_root_cause" not in s for s in rows)
    rows = c.get("/scenarios?include_ground_truth=true", headers=OP).json()
    assert all("expected_root_cause" in s for s in rows)


# --- Phase 15-J5: failure-mode tests ------------------------------------------


class _ProcessKilledError(BaseException):
    """Simulates the process dying. BaseException (like SystemExit), so the
    workflow's own `except Exception` handlers do not catch it, as with a real
    kill."""


def test_duplicate_approval_is_idempotent_but_conflicting_one_is_refused(tmp_path: Path) -> None:
    wf = _wf(tmp_path)
    pid = _propose(wf)
    first = wf.decide(pid, approve=True, approver="approver")
    again = wf.decide(pid, approve=True, approver="approver")  # retried request
    assert again.state == first.state == "approved"
    assert first.approval_expires_at == again.approval_expires_at  # not extended
    with pytest.raises(WorkflowError):
        wf.decide(pid, approve=False, approver="approver")  # contradicting decision
    with pytest.raises(WorkflowError):
        wf.decide(pid, approve=True, approver="other-approver")
    events = [a["event"] for a in wf.audit_trail(pid)]
    assert events.count("approved") == 1


def _crash_between(tmp_path: Path, where: str) -> tuple[RemediationWorkflow, str, _Exec, _Clock]:
    """Run execute() until a simulated crash at `where`, leaving durable state as a
    dead process would (no _finish)."""
    clock = _Clock()
    ex = _Exec()
    wf = _wf(tmp_path, executor=ex, clock=clock)
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")

    if where == "before_dispatch":

        async def boom(_s: str) -> Any:
            raise _ProcessKilledError

        wf._verifier.capture_baseline = boom  # type: ignore[attr-defined, method-assign]
    else:  # after dispatch: the executor ran, then the process died

        def ran_then_crash(action: RemediationAction) -> str:
            ex.calls.append(action.action_id)
            raise _ProcessKilledError

        wf._executor.execute = ran_then_crash  # type: ignore[attr-defined, method-assign]
        # A real crash never reaches _finish; emulate that.
        wf._finish = lambda *a, **k: (_ for _ in ()).throw(_ProcessKilledError())  # type: ignore[method-assign]
    with pytest.raises(_ProcessKilledError):
        asyncio.run(wf.execute(pid, actor="approver"))
    return wf, pid, ex, clock


def _restart(tmp_path: Path, clock: _Clock, ex: _Exec) -> RemediationWorkflow:
    return _wf(tmp_path, executor=ex, clock=clock)  # same DB file, new process


def test_crash_before_dispatch_recovers_to_failed_never_ran(tmp_path: Path) -> None:
    wf, pid, ex, clock = _crash_between(tmp_path, "before_dispatch")
    assert wf.get(pid).state == "executing"
    wf2 = _restart(tmp_path, clock, ex)
    assert wf2.recover_interrupted() == {"failed": [], "outcome_unknown": []}  # within lease
    clock.advance(minutes=6)
    assert wf2.recover_interrupted() == {"failed": [pid], "outcome_unknown": []}
    p = wf2.get(pid)
    assert p.state == "failed" and "never ran" in str(p.result)
    assert ex.calls == []


def test_crash_after_dispatch_is_outcome_unknown_and_never_rerun(tmp_path: Path) -> None:
    _, pid, ex, clock = _crash_between(tmp_path, "after_dispatch")
    assert ex.calls == [ACTION.action_id]
    clock.advance(minutes=6)
    wf2 = _restart(tmp_path, clock, ex)
    assert wf2.recover_interrupted()["outcome_unknown"] == [pid]
    p = asyncio.run(wf2.execute(pid, actor="approver"))  # retry after restart
    assert p.state == "outcome_unknown" and p.replayed
    assert ex.calls == [ACTION.action_id]  # at-most-once held across the crash
    assert wf2.recover_interrupted() == {"failed": [], "outcome_unknown": []}  # idempotent


def test_partial_recovery_is_recorded(tmp_path: Path) -> None:
    class _Partial(_Verifier):
        async def verify(self, service: str, *, baseline: Any = None, watch: Any = None) -> Any:
            r = await super().verify(service, baseline=baseline, watch=watch)
            return r.model_copy(update={"outcome": "partial", "still_impaired": ["db"]})

    wf = _wf(tmp_path)
    wf._verifier = _Partial()  # type: ignore[attr-defined]
    pid = _propose(wf)
    wf.decide(pid, approve=True, approver="approver")
    p = asyncio.run(wf.execute(pid, actor="approver"))
    assert p.state == "executed"
    assert p.result is not None and p.result["verification"]["outcome"] == "partial"
    assert p.result["verification"]["still_impaired"] == ["db"]


def test_schema_migration_on_existing_db(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE proposals (proposal_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE, "
        "incident_id TEXT NOT NULL, action_json TEXT NOT NULL, action_id TEXT NOT NULL, "
        "diagnosis_json TEXT NOT NULL, state TEXT NOT NULL, proposed_by TEXT NOT NULL, "
        "approved_by TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, "
        "approval_expires_at TEXT, result_json TEXT)"
    )
    con.commit()
    con.close()
    wf = RemediationWorkflow(db, executor=_Exec(), verifier=_Verifier(), watch_services=[])
    assert wf.recover_interrupted() == {"failed": [], "outcome_unknown": []}
