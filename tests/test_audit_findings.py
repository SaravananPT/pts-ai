"""Reproductions for docs/AUDIT_2027_01.md.

Each test failed before the fix for its finding (strict expected failures at 5bc33af).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from opspilot_ai.api.app import DiagnoseRequest
from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.llm_single_call import LLMSingleCall
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation import hard_cases_v2
from opspilot_ai.evaluation.ablation import route
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry
from opspilot_ai.mcp_server import build_mcp_server
from opspilot_ai.routing.evidence_router import EvidenceRouter
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis, Incident
from opspilot_ai.tools.mcp_telemetry import mcp_telemetry
from opspilot_ai.tools.signatures import classify_logs, log_faults
from opspilot_ai.tools.telemetry import ServiceMetrics, TelemetryTool
from opspilot_ai.tools.topology import default_topology

TOPO = default_topology()
CASES = hard_cases_v2.build_cases()


class _Slow(FixtureTelemetry):
    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        await asyncio.sleep(0.02)
        return await super().fetch_metrics(service)


class _Fake(Architecture):
    """An LLM tier that takes 50 ms and gives a fixed answer."""

    def __init__(self, service: str | None = None, fault: str = "error") -> None:
        self.name, self._service, self._fault = "fake", service, fault

    async def investigate(self, incident: Incident) -> Diagnosis:
        await asyncio.sleep(0.05)
        return Diagnosis(
            incident_id="I",
            architecture="fake",
            hypotheses=[
                Hypothesis(
                    service=self._service, fault_type=self._fault, confidence=0.9, rationale="x"
                )
            ]
            if self._service
            else [],
            llm_calls=1,
            latency_s=0.05,
        )


async def _diagnose(case: DevOpsCase, mid: _Fake) -> tuple[Diagnosis, float]:
    tel = _Slow(case)
    router = EvidenceRouter(tel, TOPO, V1PlusLogRules(tel, TOPO), _Fake(), mid=mid)
    start = time.perf_counter()
    diagnosis = await router.investigate(Incident(incident_id="I", description="x"))
    wall = time.perf_counter() - start
    assert diagnosis.degraded_reason is None  # the fake AI must answer, not crash
    return diagnosis, wall


# 1 -------------------------------------------------------------------------------------
@pytest.mark.parametrize("family", ["healthy-alarming", "unfamiliar"])
async def test_recorded_latency_is_the_time_the_user_waited(family: str) -> None:
    case = next(c for c in CASES if c.incident_class == family)
    diagnosis, wall = await _diagnose(case, _Fake())  # the LLM answer is rejected
    assert diagnosis.latency_s == pytest.approx(wall, rel=0.2)


# 2 -------------------------------------------------------------------------------------
async def test_asking_again_within_15_seconds_sees_new_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = TelemetryTool({"s": "http://s.invalid"}, window_s=0.01)
    reads = 0

    async def read(service: str) -> ServiceMetrics:
        nonlocal reads
        reads += 1
        return ServiceMetrics(
            service=service, total_requests=100 * reads, error_requests=reads * reads
        )

    monkeypatch.setattr(tool, "_read", read)
    first = await tool.fetch_metrics("s")
    tool.refresh()  # what the agent team does before it looks again
    assert (await tool.fetch_metrics("s")).error_requests != first.error_requests


# 3 -------------------------------------------------------------------------------------
async def test_the_single_llm_call_is_shown_the_cpu_reading() -> None:
    class _Busy(FixtureTelemetry):
        async def fetch_metrics(self, service: str) -> ServiceMetrics:
            m = await super().fetch_metrics(service)
            return m.model_copy(update={"cpu_cores": 0.97})

    single = LLMSingleCall(object(), _Busy(CASES[0]), TOPO)
    metrics, *_ = await single._collect_evidence()
    assert "0.97" in metrics


# 4 -------------------------------------------------------------------------------------
async def test_a_second_failure_upstream_of_the_first_is_reported() -> None:
    for case in (c for c in CASES if c.incident_class == "two-failures"):
        first, second = case.all_expected_root_causes()
        diagnosis, _ = await _diagnose(case, _Fake(first.service, first.fault_type))
        named = [h.service for h in diagnosis.hypotheses] + diagnosis.also_check
        assert second.service in named, case.id


# 5 -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        "no out of memory errors in the last hour",
        "heap size set to 512MB at startup",
        "load average 0.12 0.10 0.09",
        "exception count is 0",
        "queue depth 0",
        "retry after connection refused succeeded",
    ],
)
def test_harmless_lines_are_not_fault_signatures(line: str) -> None:
    assert classify_logs([line]) is None


async def test_one_harmless_known_phrase_does_not_hide_unfamiliar_logs() -> None:
    case = next(c for c in CASES if c.mechanism == "hash-rounds")
    root = case.expected_root_cause.service
    s = case.signals[root]
    noisy = s.model_copy(update={"logs": [*s.logs, "heap size set to 512MB at startup"]})
    before, *_ = await route(case, TOPO)
    after, *_ = await route(
        case.model_copy(update={"signals": {**case.signals, root: noisy}}), TOPO
    )
    assert before.tier == "mid"
    assert after.tier == "mid"


# 7 -------------------------------------------------------------------------------------
def test_the_api_defaults_to_the_final_version() -> None:
    request: Any = DiagnoseRequest(incident_id="I", description="x")
    assert request.architecture == "router_e"


# Checks that the fixes do not overreach ---------------------------------------------------
@pytest.mark.parametrize(
    ("line", "fault"),
    [
        ("No space left on device", "error"),
        ("lookup payment-service: no such host", "crash"),
        ("heap usage 96% after full collection", "memory"),
        ("load average 14.2 on 2 cores", "cpu"),
        ("x509: certificate has expired or is not yet valid", "error"),
        ("OOMKilled: container exceeded memory limit", "memory"),
    ],
)
def test_real_faults_are_still_recognised(line: str, fault: str) -> None:
    assert classify_logs([line]) == fault


def test_disagreeing_lines_are_all_reported() -> None:
    assert log_faults(["slow query 3.4s", "No space left on device"]) == {"latency", "error"}


async def test_a_plain_cascade_lists_no_second_suspect() -> None:
    for case in (c for c in CASES if c.incident_class == "unfamiliar"):
        root = case.expected_root_cause
        diagnosis, _ = await _diagnose(case, _Fake(root.service, root.fault_type))
        callers = {s.name for s in TOPO.services if root.service in s.depends_on}
        assert not callers & set(diagnosis.also_check), case.id


async def test_unconfirmed_answers_say_so() -> None:
    case = next(c for c in CASES if c.mechanism == "hash-rounds")
    root = case.expected_root_cause
    diagnosis, _ = await _diagnose(case, _Fake(root.service, root.fault_type))
    assert diagnosis.hypotheses[0].fault_type == "cpu"
    assert diagnosis.cause_confirmed is False


async def test_the_critics_second_look_also_works_through_mcp() -> None:
    class _Counting(FixtureTelemetry):
        refreshed = 0

        def refresh(self) -> None:
            self.refreshed += 1

    backend = _Counting(CASES[0])
    async with mcp_telemetry(build_mcp_server(backend, TOPO)) as source:
        await source.fetch_metrics("payment-service")
        assert backend.refreshed == 0
        source.refresh()
        await source.fetch_metrics("payment-service")
        await source.fetch_metrics("order-service")
    assert backend.refreshed == 1


def test_memory_reading_is_collected() -> None:
    text = (
        "# TYPE process_resident_memory_bytes gauge\nprocess_resident_memory_bytes 1048576\n"
        '# TYPE http_requests counter\nhttp_requests_total{status="200"} 5\n'
    )
    assert TelemetryTool._parse_metrics("s", text).memory_bytes == 1048576
