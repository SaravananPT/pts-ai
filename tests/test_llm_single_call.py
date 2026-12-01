"""Offline tests for the non-agentic single-call LLM baseline (scripted model)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage

from opspilot_ai.architectures.llm_single_call import LLMSingleCall
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


class FakeTelemetry:
    def __init__(self, metrics: dict[str, ServiceMetrics]) -> None:
        self._metrics = metrics

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]

    async def fetch_logs(self, service: str, limit: int = 40) -> list[dict[str, Any]]:
        return [{"message": f"{service} log line"}]


class FakeChatModel:
    model = "fake/model"

    def __init__(self, scripted: list[AIMessage]) -> None:
        self._scripted = scripted

    def bind_tools(self, _tools: list[Any]) -> FakeChatModel:
        return self

    async def ainvoke(self, _messages: Any) -> AIMessage:
        return self._scripted.pop(0)


def _answer(args: dict[str, Any]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "record", "args": args, "id": "c", "type": "tool_call"}],
        usage_metadata={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40},
    )


def _metrics() -> dict[str, ServiceMetrics]:
    return {
        "api-gateway": ServiceMetrics(service="api-gateway", total_requests=20, error_requests=20),
        "order-service": ServiceMetrics(
            service="order-service", total_requests=20, error_requests=20
        ),
        "payment-service": ServiceMetrics(
            service="payment-service", total_requests=20, error_requests=20
        ),
    }


async def test_single_call_produces_one_llm_call_diagnosis() -> None:
    model = FakeChatModel(
        [
            _answer(
                {
                    "root_cause_service": "payment-service",
                    "fault_type": "error",
                    "confidence": 0.8,
                    "rationale": "payment returns 5xx on every request.",
                }
            )
        ]
    )
    agent = LLMSingleCall(model, FakeTelemetry(_metrics()), default_topology())
    diag = await agent.investigate(Incident(incident_id="t", description="checkout failing"))

    assert diag.architecture == "llm_single"
    assert diag.llm_calls == 1  # the whole point: ONE call, no loop
    assert diag.tool_calls > 0  # evidence was collected deterministically
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    assert top.fault_type == "error"
    # Evidence is structured + service-attributed (equivalent surface to V3).
    assert any(e.attributed_service == "payment-service" for e in diag.evidence)


async def test_single_call_can_abstain() -> None:
    model = FakeChatModel([_answer({"root_cause_service": "", "rationale": "insufficient"})])
    agent = LLMSingleCall(model, FakeTelemetry(_metrics()), default_topology())
    diag = await agent.investigate(Incident(incident_id="t", description="d"))
    assert diag.hypotheses == []  # empty root_cause_service -> abstain
    assert diag.llm_calls == 1
