"""Tests for the adaptive router's escalate-only-when-needed logic."""

from __future__ import annotations

from opspilot_ai.routing.router import AdaptiveRouter
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis, Incident


class FakeArch:
    def __init__(self, name: str, diagnosis: Diagnosis) -> None:
        self.name = name
        self._diagnosis = diagnosis
        self.called = False

    async def investigate(self, _incident: Incident) -> Diagnosis:
        self.called = True
        return self._diagnosis


def _diag(arch: str, service: str, fault: str, conf: float, **kw: float) -> Diagnosis:
    return Diagnosis(
        incident_id="t",
        architecture=arch,
        hypotheses=[Hypothesis(service=service, fault_type=fault, confidence=conf, rationale="x")],
        **kw,  # type: ignore[arg-type]
    )


async def test_confident_cheap_result_is_kept_without_escalating() -> None:
    cheap = FakeArch(
        "v1_deterministic",
        _diag("v1_deterministic", "order-service", "error", 0.9, latency_s=0.07, tool_calls=3),
    )
    escalate = FakeArch("v2_single_agent", _diag("v2_single_agent", "x", "error", 0.8))
    router = AdaptiveRouter(cheap, escalate, confidence_threshold=0.7)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert diag.architecture == "router->v1_deterministic"
    assert escalate.called is False
    assert any(e.source == "router" for e in diag.evidence)


async def test_low_confidence_escalates_and_folds_cost() -> None:
    cheap = FakeArch(
        "v1_deterministic",
        _diag("v1_deterministic", "api-gateway", "latency", 0.6, latency_s=0.07, tool_calls=3),
    )
    escalate = FakeArch(
        "v2_single_agent",
        _diag(
            "v2_single_agent",
            "payment-service",
            "latency",
            0.85,
            latency_s=6.0,
            llm_calls=4,
            tokens=1000,
            cost_usd=0.003,
        ),
    )
    router = AdaptiveRouter(cheap, escalate, confidence_threshold=0.7)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert escalate.called is True
    assert diag.architecture == "router->v2_single_agent"
    assert diag.top_hypothesis is not None
    assert diag.top_hypothesis.service == "payment-service"
    # cheap probe's cost/latency folded in
    assert diag.latency_s == 6.07
    assert diag.tool_calls == 3
    assert diag.cost_usd == 0.003


async def test_unknown_fault_escalates_even_if_confident() -> None:
    cheap = FakeArch(
        "v1_deterministic", _diag("v1_deterministic", "x", "unknown", 0.95, latency_s=0.05)
    )
    escalate = FakeArch(
        "v2_single_agent", _diag("v2_single_agent", "payment-service", "latency", 0.8)
    )
    router = AdaptiveRouter(cheap, escalate, confidence_threshold=0.7)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert escalate.called is True
    assert diag.architecture == "router->v2_single_agent"
