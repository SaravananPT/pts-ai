"""Tests for the FastAPI backend (offline: stub architecture, no sim/LLM)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opspilot_ai.api.app import create_app
from opspilot_ai.config.settings import Settings
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident


class _StubArch:
    name = "stub"

    async def investigate(self, incident: Incident) -> Diagnosis:
        return Diagnosis(
            incident_id=incident.incident_id,
            architecture="stub",
            hypotheses=[
                Hypothesis(
                    service="payment-service", fault_type="latency", confidence=0.9, rationale="x"
                )
            ],
            # Corroborating metric evidence (P11-4): latency actually elevated.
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


def _client(api_key: str | None = None, memory: object | None = None) -> TestClient:
    settings = Settings(_env_file=None, api_key=api_key)  # type: ignore[call-arg]
    app = create_app(
        settings,
        architecture_builder=lambda _name: _StubArch(),
        memory=memory,  # type: ignore[arg-type]
    )
    return TestClient(app)


def test_health() -> None:
    assert _client().get("/health").json()["status"] == "ok"


def test_scenarios_lists_ground_truth_only_on_request() -> None:
    # Phase 15: ground truth is no longer returned by default (answer leakage).
    body = _client().get("/scenarios").json()
    ids = {s["id"] for s in body}
    assert {"payment-latency-cascade", "order-error-spike"} <= ids
    assert all("expected_root_cause" not in s for s in body)
    body = _client().get("/scenarios?include_ground_truth=true").json()
    assert all("expected_root_cause" in s for s in body)


def test_diagnose_without_auth_disabled_is_open() -> None:
    # No api_key configured -> auth disabled (local dev).
    resp = _client().post("/diagnose", json={"incident_id": "i1", "description": "d"})
    assert resp.status_code == 200
    assert resp.json()["hypotheses"][0]["service"] == "payment-service"


def test_diagnose_requires_key_when_configured() -> None:
    client = _client(api_key="secret123")
    assert (
        client.post("/diagnose", json={"incident_id": "i", "description": "d"}).status_code == 401
    )
    ok = client.post(
        "/diagnose",
        json={"incident_id": "i", "description": "d"},
        headers={"x-api-key": "secret123"},
    )
    assert ok.status_code == 200


def test_diagnose_rejects_unknown_architecture() -> None:
    resp = _client().post(
        "/diagnose",
        json={"incident_id": "i", "description": "d", "architecture": "v9"},
    )
    assert resp.status_code == 400


@pytest.mark.parametrize("arch", ["v1", "v2", "v3", "v4", "router", "router4"])
def test_known_architectures_accepted(arch: str) -> None:
    # Builder is stubbed, so this exercises validation + wiring, not real arch.
    resp = _client().post(
        "/diagnose",
        json={"incident_id": "i", "description": "d", "architecture": arch},
    )
    assert resp.status_code == 200


def test_app_reuses_one_shared_invoker_across_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    # P12-4: the default builder must hand every request the SAME LLMInvoker (and
    # thus one process-wide rate limiter), not a fresh one per request.
    captured: list[object] = []

    def fake_build(
        name: str, *, llm_settings: object = None, shared_invoker: object = None
    ) -> object:
        captured.append(shared_invoker)
        return _StubArch()

    monkeypatch.setattr("opspilot_ai.api.app.build_architecture", fake_build)
    app = create_app(Settings(_env_file=None))  # type: ignore[call-arg]  # real default builder
    client = TestClient(app)
    for _ in range(3):
        client.post(
            "/diagnose", json={"incident_id": "i", "description": "d", "architecture": "v2"}
        )
    assert len(captured) == 3
    assert captured[0] is not None
    assert all(c is captured[0] for c in captured)


def test_resolve_is_dry_run_with_authorized_plan() -> None:
    resp = _client().post("/resolve", json={"incident_id": "i", "description": "d"})
    body = resp.json()
    assert resp.status_code == 200
    assert body["proposed_action"]["action_type"] == "restart_service"
    assert body["proposed_action"]["target"] == "payment-service"
    assert body["authorized"] is True
    assert "dry-run" in body["note"]  # execution not exposed over HTTP


def test_incidents_empty_without_memory() -> None:
    assert _client().get("/incidents").json() == []


def test_incidents_returns_recorded(tmp_path: object) -> None:
    from pathlib import Path

    from opspilot_ai.memory.store import IncidentMemory
    from opspilot_ai.schemas.remediation import ResolutionReport

    mem = IncidentMemory(Path(str(tmp_path)) / "m.db")
    mem.record(ResolutionReport(incident_id="past-1", diagnosed_service="payment-service"))
    body = _client(memory=mem).get("/incidents").json()
    assert len(body) == 1
    assert body[0]["incident_id"] == "past-1"
