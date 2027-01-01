"""Reading real services: crashes, old errors, other metric names, your own service map."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.config.settings import get_settings
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.ten_services import build_cases, ten_service_topology
from opspilot_ai.routing.evidence_router import EvidenceRouter
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools import telemetry as telemetry_module
from opspilot_ai.tools.telemetry import ServiceMetrics, TelemetryTool, _delta
from opspilot_ai.tools.topology import Topology, configured_topology, default_topology

ROOT = Path(__file__).resolve().parents[1]


def _serve(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(
        telemetry_module.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


async def test_crashed_service_has_no_logs_instead_of_an_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    _serve(monkeypatch, refuse)
    tool = TelemetryTool({"a": "http://a.test"})
    assert await tool.fetch_logs("a") == []
    assert (await tool.fetch_metrics("a")).reachable is False


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"logs": "x"}'])
async def test_unusable_log_replies_are_ignored(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(200, content=body))
    assert await TelemetryTool({"a": "http://a.test"}).fetch_logs("a") == []


def _counters(ok: int, err: int, *, prefix: str = "sim_", status: str = "status") -> str:
    n = f"{prefix}http_requests_total"
    return (
        f'# TYPE {n} counter\n{n}{{path="/x",{status}="200"}} {ok}\n'
        f'{n}{{path="/x",{status}="503"}} {err}\n'
    )


async def test_window_ignores_old_errors_and_sees_new_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = {
        "old.test": [_counters(600, 400), _counters(700, 400)],
        "new.test": [_counters(100_000, 0), _counters(100_010, 90)],
    }
    _serve(monkeypatch, lambda r: httpx.Response(200, text=replies[r.url.host].pop(0)))
    tool = TelemetryTool({"old": "http://old.test", "new": "http://new.test"}, window_s=0.01)
    assert (await tool.fetch_metrics("old")).error_rate == 0
    assert (await tool.fetch_metrics("new")).error_rate == pytest.approx(0.9)


def test_delta_keeps_totals_when_it_cannot_subtract() -> None:
    before = ServiceMetrics(service="a", total_requests=100, error_requests=50, start_time_s=1)
    restarted = ServiceMetrics(service="a", total_requests=120, error_requests=0, start_time_s=2)
    assert _delta(before, restarted) == restarted
    assert _delta(before, before) == before  # no traffic: never turned into "healthy"
    down = ServiceMetrics(service="a", reachable=False)
    assert _delta(before, down) == down
    assert _delta(down, before) == before


async def test_standard_metric_names_are_understood(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _counters(50, 50, prefix="", status="code")
    _serve(monkeypatch, lambda r: httpx.Response(200, text=text))
    assert (await TelemetryTool({"a": "http://a.test"}).fetch_metrics("a")).error_rate == 0.5


def test_own_services_load_from_a_file_and_cannot_be_restarted_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "topology_file", str(ROOT / "examples/topology.json"))
    topology = configured_topology()
    assert topology.names() == ["web", "orders", "users", "db-proxy"]
    assert topology.restartable() == []
    assert default_topology().restartable() == default_topology().names()


@pytest.mark.parametrize(
    "services",
    [
        [],
        [{"name": "a", "url": "http://a", "depends_on": ["missing"]}],
        [{"name": "a", "url": "http://a"}, {"name": "a", "url": "http://b"}],
        [{"name": "a", "url": "file:///etc/passwd"}],
        [{"name": "a; rm -rf /", "url": "http://a"}],
        [{"name": "a", "url": "http://a", "restartible": True}],
    ],
)
def test_bad_service_maps_are_refused(services: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        Topology.model_validate({"services": services})


async def test_a_second_failure_is_listed() -> None:
    topo = ten_service_topology()
    for case in (c for c in build_cases() if c.incident_class == "two-failures"):
        tel = FixtureTelemetry(case)
        rules = V1PlusLogRules(tel, topo)
        d = await EvidenceRouter(tel, topo, rules, rules).investigate(
            Incident(incident_id="I", description="x")
        )
        assert d.top_hypothesis is not None
        causes = {
            case.expected_root_cause.service,
            *(c.service for c in case.expected_root_causes_secondary),
        }
        assert causes <= {d.top_hypothesis.service, *d.also_check}


@pytest.mark.parametrize(("status", "body"), [(404, "nope"), (401, ""), (200, "<html>hi</html>")])
async def test_a_service_we_cannot_read_is_neither_healthy_nor_crashed(
    monkeypatch: pytest.MonkeyPatch, status: int, body: str
) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(status, text=body))
    topo = default_topology()
    tel = TelemetryTool(topo.endpoints())
    rules = V1PlusLogRules(tel, topo)
    d = await EvidenceRouter(tel, topo, rules, rules).investigate(
        Incident(incident_id="I", description="x")
    )
    assert d.verdict == "insufficient_evidence"
    assert d.top_hypothesis is None
    assert "cannot read metrics from: api-gateway" in (d.abstention_reason or "")
