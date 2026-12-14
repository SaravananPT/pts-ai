"""Phase 15: correlation IDs, Prometheus metrics, readiness (offline)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from opspilot_ai.api.app import create_app
from opspilot_ai.config.settings import Settings
from test_remediation_workflow import APPROVER, BODY, OP, _Stub, _wf


def _client(tmp: Path) -> TestClient:
    settings = Settings(api_key=SecretStr("op-key"), approver_api_key=SecretStr("approver-key"))
    return TestClient(
        create_app(settings, architecture_builder=lambda _n: _Stub(), workflow=_wf(tmp))
    )


def test_request_id_generated_and_propagated(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r = c.get("/health")
    assert len(r.headers["X-Request-ID"]) == 32
    r = c.get("/health", headers={"X-Request-ID": "trace-abc-123"})
    assert r.headers["X-Request-ID"] == "trace-abc-123"
    r = c.get("/health", headers={"X-Request-ID": "x" * 500})  # oversized: replaced
    assert r.headers["X-Request-ID"] != "x" * 500


def test_prometheus_metrics_cover_http_diagnosis_and_remediation(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post("/diagnose", json=BODY, headers=OP)
    pid = c.post("/remediation/proposals", json=BODY, headers=OP).json()["proposal"]["proposal_id"]
    c.post(f"/remediation/proposals/{pid}/decision", json={"approve": False}, headers=APPROVER)
    text = c.get("/metrics").text
    assert 'opspilot_http_requests_total{method="POST",route="/diagnose",status="200"} 1.0' in text
    assert 'opspilot_diagnoses_total{architecture="stub",verdict="incident"} 2.0' in text
    assert 'opspilot_remediation_transitions_total{state="proposed"} 1.0' in text
    assert 'opspilot_remediation_transitions_total{state="rejected"} 1.0' in text
    # Route templates, not raw ids, as labels (bounded cardinality).
    assert pid not in text


def test_readiness(tmp_path: Path) -> None:
    assert _client(tmp_path).get("/ready").json() == {"status": "ready"}


def test_a2a_phase_histogram_from_diagnosis() -> None:
    from opspilot_ai.api.metrics import ApiMetrics
    from opspilot_ai.schemas.incident import Diagnosis

    m = ApiMetrics()
    m.observe_diagnosis(
        Diagnosis(
            incident_id="i",
            architecture="v5e",
            a2a_timing={"wall_s": 0.08, "transport_s": 0.016, "agent_inference_s": 1.2},
        )
    )
    text = m.render().decode()
    assert 'opspilot_a2a_phase_seconds_count{phase="transport"} 1.0' in text
    assert 'opspilot_a2a_phase_seconds_count{phase="wall"} 1.0' in text
