"""Phase 15: console backend (history, replay mode, topology, benchmarks, CORS)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from opspilot_ai.api.app import create_app
from opspilot_ai.config.settings import Settings
from test_remediation_workflow import APPROVER, BODY, OP, _Stub, _wf

ROOT = Path(__file__).resolve().parents[1]


def _client(tmp: Path, **kw: object) -> TestClient:
    settings = Settings(
        api_key=SecretStr("op-key"),
        approver_api_key=SecretStr("approver-key"),
        remediation_db=str(tmp / "console.db"),
        benchmarks_dir=str(ROOT / "benchmarks"),
        **kw,
    )
    return TestClient(
        create_app(settings, architecture_builder=lambda _n: _Stub(), workflow=_wf(tmp))
    )


def test_history_is_recorded_with_request_id(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post("/diagnose", json=BODY, headers=OP | {"X-Request-ID": "req-123"})
    rows = c.get("/history", headers=OP).json()
    assert len(rows) == 1 and rows[0]["request_id"] == "req-123" and rows[0]["mode"] == "live"
    full = c.get(f"/history/{rows[0]['record_id']}", headers=OP).json()
    assert full["diagnosis"]["incident_id"] == BODY["incident_id"]
    assert c.get("/history/nope", headers=OP).status_code == 404
    assert c.get("/history").status_code == 401  # authenticated


def test_fixtures_hide_ground_truth_and_reject_heldout(tmp_path: Path) -> None:
    c = _client(tmp_path)
    fx = c.get("/fixtures", headers=OP).json()
    assert len(fx) == 54 and set(fx[0]) == {"id", "symptom"}
    assert all(f["id"].startswith("p15-dev-") for f in fx)
    r = c.post("/diagnose", json=BODY | {"fixture_case": "p15-heldout-001"}, headers=OP)
    assert r.status_code == 404  # held-out is never served


def test_replay_topology_and_unreachable_live(tmp_path: Path) -> None:
    c = _client(tmp_path)
    t = c.get("/topology?fixture_case=p15-dev-018", headers=OP).json()
    assert t["mode"] == "replay:p15-dev-018"
    assert {s["name"] for s in t["services"]} >= {"api-gateway", "payment-service"}
    assert all("depends_on" in s for s in t["services"])
    live = c.get("/topology", headers=OP).json()  # simulation not running in tests
    assert live["mode"] == "live" and not any(s["reachable"] for s in live["services"])


def test_replay_proposal_can_never_execute(tmp_path: Path) -> None:
    c = _client(tmp_path, remediation_execution_enabled=True)
    body = BODY | {"fixture_case": "p15-dev-018"}
    pid = c.post("/remediation/proposals", json=body, headers=OP).json()["proposal"]["proposal_id"]
    c.post(f"/remediation/proposals/{pid}/decision", json={"approve": True}, headers=APPROVER)
    r = c.post(f"/remediation/proposals/{pid}/execute", headers=APPROVER)
    assert r.status_code == 409 and "replay" in r.json()["detail"]
    listed = c.get("/remediation/proposals", headers=OP).json()
    assert [p["proposal_id"] for p in listed] == [pid] and listed[0]["state"] == "approved"


def test_benchmarks_keep_categories_separate(tmp_path: Path) -> None:
    b = _client(tmp_path).get("/benchmarks", headers=OP).json()
    assert "RETROSPECTIVE" in b["retrospective"]["kind"]
    assert b["deterministic"]["rows"] and b["routing"]["splits"]["heldout"]
    pilot = [r for r in b["live"]["rows"] if r["run"].startswith("pilot")]
    assert {r["architecture"] for r in pilot} == {"v4e_evidence_gated", "v5e_evidence_gated"}
    assert "not conclusive" in pilot[0]["run"]


def test_architectures_and_cors(tmp_path: Path) -> None:
    c = _client(tmp_path)
    archs = c.get("/architectures").json()
    assert {a["id"] for a in archs} >= {"v1", "v4e", "v5e", "router_e"}
    pre = c.options(
        "/diagnose",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-api-key,content-type",
        },
    )
    assert pre.headers.get("access-control-allow-origin") == "http://localhost:5173"
    evil = c.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers


def test_rate_limited_responses_are_readable_cross_origin(tmp_path: Path) -> None:
    c = _client(tmp_path, api_burst=1)
    origin = {"Origin": "http://localhost:5173"}
    c.post("/diagnose", json=BODY, headers=OP | origin)
    r = c.post("/diagnose", json=BODY, headers=OP | origin)
    assert r.status_code == 429
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_architecture_failure_is_typed_502_readable_cross_origin(tmp_path: Path) -> None:
    from opspilot_ai.schemas.incident import Diagnosis, Incident

    class _Broken:
        name = "broken"

        async def investigate(self, incident: Incident) -> Diagnosis:
            raise RuntimeError("provider exploded with secret detail")

    settings = Settings(api_key=SecretStr("op-key"), remediation_db=str(tmp_path / "c.db"))
    c = TestClient(
        create_app(settings, architecture_builder=lambda _n: _Broken(), workflow=_wf(tmp_path))
    )
    r = c.post("/diagnose", json=BODY, headers=OP | {"Origin": "http://localhost:5173"})
    assert r.status_code == 502 and "RuntimeError" in r.json()["detail"]
    assert "secret detail" not in r.text  # internals are logged, not returned
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_mcp_transport_gives_the_same_diagnosis_and_reports_tool_calls(tmp_path: Path) -> None:
    from pydantic import SecretStr

    settings = Settings(
        api_key=SecretStr("op"),
        remediation_db=str(tmp_path / "r.db"),
        benchmarks_dir=str(tmp_path),
    )
    c = TestClient(create_app(settings))
    body = {
        "incident_id": "INC-m",
        "description": "checkout failing",
        "architecture": "v1_log_rules",
        "fixture_case": "p15-dev-018",
    }
    h = {"X-API-Key": "op"}
    direct = c.post("/diagnose", headers=h, json=body).json()
    mcp = c.post("/diagnose", headers=h, json=body | {"telemetry_transport": "mcp"}).json()
    assert mcp["hypotheses"] == direct["hypotheses"]
    assert any(
        n.startswith("telemetry via MCP:") and "0 errors" in n for n in mcp["validation_notes"]
    )
    tools = {s["name"] for s in mcp["spans"] if s["agent"] == "mcp"}
    assert "mcp.get_service_metrics" in tools
    assert c.get("/history", headers=h).json()[0]["mode"] == "replay:p15-dev-018+mcp"
    bad = c.post("/diagnose", headers=h, json=body | {"telemetry_transport": "grpc"})
    assert bad.status_code == 422
