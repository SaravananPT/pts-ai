"""Offline tests for the V2 single agent (scripted fake chat model, no network)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage

from opspilot_ai.architectures.v2_single_agent import V2SingleAgent, _normalize_fault
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


class FakeTelemetry:
    def __init__(self, metrics: dict[str, ServiceMetrics]) -> None:
        self._metrics = metrics

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]

    async def fetch_logs(self, service: str, limit: int = 40) -> list[dict[str, Any]]:
        return [{"event": "request", "service": service, "status": 502}]


class FakeChatModel:
    """Returns scripted AIMessages in order; records the tools it was bound with."""

    model = "fake/model"

    def __init__(self, scripted: list[AIMessage]) -> None:
        self._scripted = scripted
        self.bound_tools: list[Any] | None = None

    def bind_tools(self, tools: list[Any]) -> FakeChatModel:
        self.bound_tools = tools
        return self

    async def ainvoke(self, _messages: Any) -> AIMessage:
        return self._scripted.pop(0)


def _ai(tool_name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": tool_name, "args": args, "id": call_id, "type": "tool_call"}],
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )


def _latency_metrics() -> dict[str, ServiceMetrics]:
    return {
        "api-gateway": ServiceMetrics(
            service="api-gateway",
            total_requests=20,
            error_requests=20,
            dependency_failures={"order-service": {"5xx": 20}},
        ),
        "order-service": ServiceMetrics(
            service="order-service",
            total_requests=20,
            error_requests=20,
            dependency_failures={"payment-service": {"timeout": 20}},
        ),
        "payment-service": ServiceMetrics(service="payment-service"),
    }


async def test_agent_investigates_then_submits_diagnosis() -> None:
    scripted = [
        _ai("get_service_metrics", {"service": "order-service"}, "c1"),
        _ai("get_service_metrics", {"service": "payment-service"}, "c2"),
        _ai(
            "submit_diagnosis",
            {
                "root_cause_service": "payment-service",
                "fault_type": "latency",
                "confidence": 0.8,
                "rationale": "order times out calling payment; payment is slow.",
                "remediation": "scale payment-service",
            },
            "c3",
        ),
    ]
    agent = V2SingleAgent(
        FakeChatModel(scripted), FakeTelemetry(_latency_metrics()), default_topology()
    )
    diag = await agent.investigate(Incident(incident_id="t", description="checkout failing"))

    assert diag.architecture == "v2_single_agent"
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    assert top.fault_type == "latency"
    assert diag.llm_calls == 3
    assert diag.tool_calls == 2
    assert diag.tokens == 45
    assert diag.recommended_remediation == "scale payment-service"
    assert len(diag.evidence) == 2


async def test_agent_tools_were_bound() -> None:
    model = FakeChatModel(
        [
            _ai(
                "submit_diagnosis",
                {"root_cause_service": "x", "fault_type": "error", "rationale": "y"},
                "c1",
            )
        ]
    )
    agent = V2SingleAgent(model, FakeTelemetry(_latency_metrics()), default_topology())
    await agent.investigate(Incident(incident_id="t", description="d"))
    assert model.bound_tools is not None
    names = {t.name for t in model.bound_tools}
    assert {"get_services", "get_service_metrics", "get_service_logs", "submit_diagnosis"} == names


async def test_no_diagnosis_when_agent_never_submits() -> None:
    # Agent replies with no tool calls -> loop ends, empty diagnosis.
    model = FakeChatModel([AIMessage(content="I give up")])
    agent = V2SingleAgent(model, FakeTelemetry(_latency_metrics()), default_topology())
    diag = await agent.investigate(Incident(incident_id="t", description="d"))
    assert diag.hypotheses == []
    assert diag.llm_calls == 1


def _error_metrics() -> dict[str, ServiceMetrics]:
    """payment-service metrics corroborate an 'error' fault (error_rate == 1.0)."""
    return {
        "api-gateway": ServiceMetrics(service="api-gateway"),
        "order-service": ServiceMetrics(service="order-service"),
        "payment-service": ServiceMetrics(
            service="payment-service", total_requests=20, error_requests=20
        ),
    }


async def test_evidence_is_service_attributed_and_corroborates() -> None:
    # Regression (P12): V2 evidence must carry exact structured provenance
    # (service + data) so the deterministic remediation validator can attribute
    # and corroborate it. Previously V2 stored only free-text source, so a correct
    # V2 diagnosis could never become an eligible automated first response.
    scripted = [
        _ai("get_service_metrics", {"service": "payment-service"}, "c1"),
        _ai(
            "submit_diagnosis",
            {
                "root_cause_service": "payment-service",
                "fault_type": "error",
                "confidence": 0.8,
                "rationale": "payment-service is returning 5xx on every request.",
            },
            "c2",
        ),
    ]
    agent = V2SingleAgent(
        FakeChatModel(scripted), FakeTelemetry(_error_metrics()), default_topology()
    )
    diag = await agent.investigate(Incident(incident_id="t", description="checkout failing"))

    ev = diag.evidence[0]
    assert ev.source == "metrics:payment-service"
    assert ev.service == "payment-service"
    assert ev.attributed_service == "payment-service"
    assert ev.data.get("service") == "payment-service"

    # The deterministic validator can now attribute + corroborate -> eligible action.
    plan = plan_remediation(diag)
    assert plan.action is not None
    assert plan.action.target == "payment-service"


async def test_logs_evidence_is_service_attributed() -> None:
    # get_service_logs evidence must also carry structured provenance for the
    # log-signature corroboration path.
    scripted = [
        _ai("get_service_logs", {"service": "payment-service"}, "c1"),
        _ai(
            "submit_diagnosis",
            {
                "root_cause_service": "payment-service",
                "fault_type": "error",
                "confidence": 0.8,
                "rationale": "logs show 502s.",
            },
            "c2",
        ),
    ]
    agent = V2SingleAgent(
        FakeChatModel(scripted), FakeTelemetry(_error_metrics()), default_topology()
    )
    diag = await agent.investigate(Incident(incident_id="t", description="d"))

    ev = diag.evidence[0]
    assert ev.source == "logs:payment-service"
    assert ev.attributed_service == "payment-service"
    assert isinstance(ev.data.get("logs"), list)


async def test_malformed_diagnosis_is_rejected_then_resubmitted() -> None:
    # Regression (P12): submit_diagnosis args are validated against _DiagnosisArg.
    # A malformed submission (confidence out of [0,1]) must NOT finalize the loop;
    # the agent is asked to resubmit, and the valid resubmission wins.
    scripted = [
        _ai(
            "submit_diagnosis",
            {
                "root_cause_service": "payment-service",
                "fault_type": "error",
                "confidence": 5.0,  # invalid: le=1.0
                "rationale": "bad confidence",
            },
            "c1",
        ),
        _ai(
            "submit_diagnosis",
            {
                "root_cause_service": "payment-service",
                "fault_type": "error",
                "confidence": 0.8,
                "rationale": "corrected submission",
            },
            "c2",
        ),
    ]
    agent = V2SingleAgent(
        FakeChatModel(scripted), FakeTelemetry(_error_metrics()), default_topology()
    )
    diag = await agent.investigate(Incident(incident_id="t", description="d"))

    top = diag.top_hypothesis
    assert top is not None
    assert top.confidence == 0.8  # the valid resubmission, not the rejected one
    assert diag.llm_calls == 2  # the rejected submission did not end the loop


def test_normalize_fault() -> None:
    assert _normalize_fault("Latency") == "latency"
    assert _normalize_fault("timeout") == "latency"
    assert _normalize_fault("5xx errors") == "error"
    assert _normalize_fault("OOM / memory leak") == "memory"
    assert _normalize_fault("process crash") == "crash"
