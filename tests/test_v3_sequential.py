"""Offline tests for the V3 sequential pipeline (scripted fake model)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage

from opspilot_ai.architectures.v3_sequential import V3Sequential
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


class FakeTelemetry:
    def __init__(self, metrics: dict[str, ServiceMetrics]) -> None:
        self._metrics = metrics

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]


class FakeChatModel:
    model = "fake/model"

    def __init__(self, scripted: list[AIMessage]) -> None:
        self._scripted = scripted

    def bind_tools(self, _tools: list[Any]) -> FakeChatModel:
        return self

    async def ainvoke(self, _messages: Any) -> AIMessage:
        return self._scripted.pop(0)


def _tool_ai(args: dict[str, Any]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "record", "args": args, "id": "c", "type": "tool_call"}],
        usage_metadata={"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
    )


def _slow_metrics() -> dict[str, ServiceMetrics]:
    # Uniform latency, no errors, no dependency failures (the hard scenario).
    return {
        "api-gateway": ServiceMetrics(service="api-gateway", total_requests=10, avg_latency_s=1.5),
        "order-service": ServiceMetrics(
            service="order-service", total_requests=10, avg_latency_s=1.5
        ),
        "payment-service": ServiceMetrics(
            service="payment-service", total_requests=10, avg_latency_s=1.5
        ),
    }


async def test_pipeline_runs_two_llm_steps_and_diagnoses() -> None:
    scripted = [
        _tool_ai({"summary": "all slow", "suspect_services": ["payment-service"]}),
        _tool_ai(
            {
                "root_cause_service": "payment-service",
                "fault_type": "latency",
                "confidence": 0.8,
                "rationale": "deepest service, no slow downstream",
                "remediation": "scale payment",
            }
        ),
    ]
    v3 = V3Sequential(FakeChatModel(scripted), FakeTelemetry(_slow_metrics()), default_topology())
    diag = await v3.investigate(Incident(incident_id="t", description="slow checkout"))

    assert diag.architecture == "v3_sequential"
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    assert top.fault_type == "latency"
    assert diag.llm_calls == 2
    assert diag.tool_calls == 3  # one metric fetch per service
    assert diag.tokens == 60  # 2 steps * 30


async def test_pipeline_handles_empty_rca() -> None:
    scripted = [
        _tool_ai({"summary": "unclear", "suspect_services": []}),
        AIMessage(content="no tool call"),  # RCA step returns nothing usable
    ]
    v3 = V3Sequential(FakeChatModel(scripted), FakeTelemetry(_slow_metrics()), default_topology())
    diag = await v3.investigate(Incident(incident_id="t", description="d"))
    assert diag.hypotheses == []
