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
from opspilot_ai.tools.signatures import classify_logs
from opspilot_ai.tools.telemetry import ServiceMetrics, TelemetryTool, _delta, log_messages
from opspilot_ai.tools.topology import Topology, configured_topology, default_topology

_UNRELATED = "# TYPE go_goroutines gauge\ngo_goroutines 42\n"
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
    idle = _delta(before, before)  # no new traffic: old errors are not recent errors
    assert (idle.total_requests, idle.error_requests, idle.avg_latency_s) == (0, 0, 0)
    blind = ServiceMetrics(service="a", unreadable=True)
    assert _delta(blind, before).error_requests == 0  # no baseline to compare with
    down = ServiceMetrics(service="a", reachable=False)
    assert _delta(before, down) == down
    assert _delta(down, before).error_requests == 0


async def test_standard_metric_names_are_understood(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _counters(50, 50, prefix="", status="code")
    _serve(monkeypatch, lambda r: httpx.Response(200, text=text))
    assert (await TelemetryTool({"a": "http://a.test"}).fetch_metrics("a")).error_rate == 0.5


def test_own_services_load_from_a_file_and_cannot_be_restarted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(get_settings(), "topology_file", str(ROOT / "examples/topology.json"))
    topology = configured_topology()
    assert topology.names() == ["web", "orders", "users", "db-proxy"]
    assert topology.restartable() == []
    own = tmp_path / "own.json"
    own.write_text('{"services": [{"name": "a", "url": "http://a", "restartable": true}]}')
    monkeypatch.setattr(get_settings(), "topology_file", str(own))
    with pytest.raises(ValueError, match="diagnosis-only"):
        configured_topology()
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


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, "nope"),
        (401, ""),
        (200, "<html>hi</html>"),
        (200, _UNRELATED),
    ],
)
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


async def test_logs_are_cleaned_where_they_enter(monkeypatch: pytest.MonkeyPatch) -> None:
    logs = [
        {"message": "password=Hunter2Pass", "token": "secret123"},
        {"event": "fault.injected", "fault_type": "latency"},  # the simulation's answer key
        {"event": "request", "path": "/_control/fault"},
        {"event": "request", "status": 200, "timestamp": "2027-01-01T21:09:42.429Z"},
    ]
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"logs": logs}))
    got = await TelemetryTool({"a": "http://a.test"}).fetch_logs("a")
    assert len(got) == 2
    assert "Hunter2Pass" not in str(got) and "secret123" not in str(got)
    assert log_messages(got)[1] == "request status=200"  # no timestamp digits


def test_short_signatures_match_whole_words_only() -> None:
    assert classify_logs(["took 14290 ms in room 7"]) is None
    assert classify_logs(["HTTP 429 from upstream"]) == "error"
    assert classify_logs(["OOMKilled"]) == classify_logs(["kernel: oom-kill"]) == "memory"


async def test_no_traffic_is_not_called_healthy() -> None:
    case = build_cases()[9]  # healthy, with no suspicious log line
    quiet = {n: s.model_copy(update={"total_requests": 0}) for n, s in case.signals.items()}
    quiet = {n: s.model_copy(update={"error_requests": 0}) for n, s in quiet.items()}
    tel, topo = FixtureTelemetry(case.model_copy(update={"signals": quiet})), ten_service_topology()
    rules = V1PlusLogRules(tel, topo)
    d = await EvidenceRouter(tel, topo, rules, rules).investigate(
        Incident(incident_id="I", description="x")
    )
    assert d.verdict == "insufficient_evidence"
    assert "no requests seen" in (d.abstention_reason or "")


def _usage(cpu_seconds: float, latency_sum: float, count: int) -> str:
    return (
        f"# TYPE process_cpu_seconds_total counter\nprocess_cpu_seconds_total {cpu_seconds}\n"
        f'# TYPE http_requests_total counter\nhttp_requests_total{{status="200"}} {count}\n'
        "# TYPE http_request_duration_seconds summary\n"
        f"http_request_duration_seconds_sum {latency_sum}\n"
        f"http_request_duration_seconds_count {count}\n"
    )


@pytest.mark.parametrize(
    ("cpu_used", "latency", "expected"),
    [(0.2, 2.0, "cpu"), (0.0, 2.0, "latency"), (0.2, 0.1, None)],
    ids=["slow-and-busy", "slow-but-idle-cpu", "busy-but-fast"],
)
async def test_cpu_is_named_only_when_slow_and_busy(
    monkeypatch: pytest.MonkeyPatch, cpu_used: float, latency: float, expected: str | None
) -> None:
    replies = [_usage(500, 50, 1000), _usage(500 + cpu_used, 50 + 10 * latency, 1010)]
    _serve(
        monkeypatch,
        lambda r: httpx.Response(
            200, text=replies.pop(0) if r.url.path == "/metrics" else '{"logs": []}'
        ),
    )
    topo = Topology.model_validate({"services": [{"name": "a", "url": "http://a.test"}]})
    tel = TelemetryTool(topo.endpoints(), window_s=0.1)
    d = await EvidenceRouter(
        tel, topo, V1PlusLogRules(tel, topo), V1PlusLogRules(tel, topo)
    ).investigate(Incident(incident_id="I", description="x"))
    top = d.top_hypothesis
    assert (top.fault_type if top else None) == expected


@pytest.mark.parametrize(
    ("order_cores", "payment_latency", "expected"),
    [
        (0.9, 0.0, ("order-service", "cpu")),  # too busy to hear a healthy dependency
        (0.9, 4.0, ("payment-service", "latency")),  # the dependency really is slow
        (None, 0.0, ("payment-service", "latency")),  # CPU unknown: behaviour unchanged
    ],
)
async def test_an_overloaded_caller_does_not_get_its_dependency_blamed(
    order_cores: float | None, payment_latency: float, expected: tuple[str, str]
) -> None:
    def metrics(name: str, **kw: Any) -> ServiceMetrics:
        return ServiceMetrics(service=name, **{"total_requests": 10, **kw})

    readings = {
        "api-gateway": metrics(
            "api-gateway",
            error_requests=10,
            avg_latency_s=3.0,
            dependency_failures={"order-service": {"timeout": 10}},
        ),
        "order-service": metrics(
            "order-service",
            error_requests=10,
            avg_latency_s=6.4,
            cpu_cores=order_cores,
            dependency_failures={"payment-service": {"timeout": 10}},
        ),
        "payment-service": metrics("payment-service", avg_latency_s=payment_latency),
    }

    class _Source:
        async def fetch_metrics(self, service: str) -> ServiceMetrics:
            return readings[service]

        async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
            return []

    topo, tel = default_topology(), _Source()
    rules = V1PlusLogRules(tel, topo)
    d = await EvidenceRouter(tel, topo, rules, rules).investigate(
        Incident(incident_id="I", description="x")
    )
    assert d.top_hypothesis is not None
    assert (d.top_hypothesis.service, d.top_hypothesis.fault_type) == expected
