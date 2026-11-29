"""Tests for the adaptive router's escalate-only-when-needed logic."""

from __future__ import annotations

from opspilot_ai.routing.router import AdaptiveRouter, MultiTierRouter
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.tools.telemetry import ServiceMetrics


class FakeArch:
    def __init__(self, name: str, diagnosis: Diagnosis) -> None:
        self.name = name
        self._diagnosis = diagnosis
        self.called = False

    async def investigate(self, _incident: Incident) -> Diagnosis:
        self.called = True
        return self._diagnosis


def _corroborating(service: str, fault: str) -> Evidence:
    m = ServiceMetrics(service=service, total_requests=100, reachable=fault != "crash")
    if fault == "error":
        m.error_requests = 90
    elif fault == "latency":
        m.avg_latency_s = 3.0
    return Evidence(source=f"metrics:{service}", observation="m", data=m.model_dump())


def _diag(arch: str, service: str, fault: str, conf: float, **kw: float) -> Diagnosis:
    # Include evidence that corroborates the claim so the router's evidence-
    # sufficiency gate (P11-9) keeps a genuinely supported confident result.
    return Diagnosis(
        incident_id="t",
        architecture=arch,
        hypotheses=[Hypothesis(service=service, fault_type=fault, confidence=conf, rationale="x")],
        evidence=[_corroborating(service, fault)],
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


# --- multi-tier router -----------------------------------------------------
def _metric(
    service: str,
    *,
    error_rate: float = 0.0,
    latency: float = 0.0,
    reachable: bool = True,
    deps: dict | None = None,
) -> Evidence:
    total = 10
    return Evidence(
        source=f"metrics:{service}",
        observation="m",
        data={
            "service": service,
            "total_requests": total,
            "error_requests": int(error_rate * total),
            "avg_latency_s": latency,
            "reachable": reachable,
            "dependency_failures": deps or {},
        },
    )


def _probe(hyps: list[Hypothesis], evidence: list[Evidence]) -> Diagnosis:
    return Diagnosis(
        incident_id="t",
        architecture="v1_deterministic",
        hypotheses=hyps,
        evidence=evidence,
        latency_s=0.07,
        tool_calls=3,
    )


async def test_multitier_keeps_confident_cheap_result() -> None:
    cheap = FakeArch(
        "v1_deterministic",
        _probe(
            [
                Hypothesis(
                    service="order-service", fault_type="error", confidence=0.9, rationale="x"
                )
            ],
            [_metric("order-service", error_rate=0.9)],
        ),
    )
    mid = FakeArch("v3_sequential", _diag("v3_sequential", "x", "error", 0.8))
    heavy = FakeArch("v4_langgraph", _diag("v4_langgraph", "x", "error", 0.8))
    router = MultiTierRouter(cheap, mid, heavy)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert diag.architecture == "router->v1_deterministic"
    assert mid.called is False and heavy.called is False


async def test_multitier_simple_incident_escalates_to_mid() -> None:
    # Low confidence, single anomalous service, no cascade -> complexity 1 -> mid.
    cheap = FakeArch(
        "v1_deterministic",
        _probe(
            [
                Hypothesis(
                    service="order-service", fault_type="error", confidence=0.5, rationale="x"
                )
            ],
            [_metric("order-service", error_rate=0.9), _metric("payment-service")],
        ),
    )
    mid = FakeArch("v3_sequential", _diag("v3_sequential", "order-service", "error", 0.8))
    heavy = FakeArch("v4_langgraph", _diag("v4_langgraph", "x", "error", 0.8))
    router = MultiTierRouter(cheap, mid, heavy, complexity_threshold=2)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert mid.called is True and heavy.called is False
    assert diag.architecture == "router->v3_sequential"
    assert diag.tool_calls == 3  # probe cost folded in


async def test_multitier_complex_cascade_escalates_to_heavy() -> None:
    # Low confidence + multiple anomalous services + a cascade -> heavy tier (V4).
    cheap = FakeArch(
        "v1_deterministic",
        _probe(
            [
                Hypothesis(
                    service="api-gateway", fault_type="unknown", confidence=0.4, rationale="x"
                )
            ],
            [
                _metric("api-gateway", error_rate=0.9, deps={"order-service": {"timeout": 5}}),
                _metric("order-service", latency=2.0, deps={"payment-service": {"timeout": 5}}),
                _metric("payment-service", latency=4.0),
            ],
        ),
    )
    mid = FakeArch("v3_sequential", _diag("v3_sequential", "x", "latency", 0.8))
    heavy = FakeArch("v4_langgraph", _diag("v4_langgraph", "payment-service", "latency", 0.85))
    router = MultiTierRouter(cheap, mid, heavy, complexity_threshold=2)

    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert heavy.called is True and mid.called is False
    assert diag.architecture == "router->v4_langgraph"
    assert diag.top_hypothesis is not None
    assert diag.top_hypothesis.service == "payment-service"


async def test_router_escalates_confident_but_unsupported_probe() -> None:
    # P11-9: the probe is highly confident, but its OWN evidence (healthy metrics)
    # does not support the 'error' claim => escalate on evidence insufficiency,
    # catching a confidently-incorrect V1.
    healthy = ServiceMetrics(service="order-service", total_requests=100, error_requests=0)
    cheap = FakeArch(
        "v1_deterministic",
        Diagnosis(
            incident_id="t",
            architecture="v1_deterministic",
            hypotheses=[
                Hypothesis(
                    service="order-service", fault_type="error", confidence=0.95, rationale="x"
                )
            ],
            evidence=[
                Evidence(
                    source="metrics:order-service", observation="ok", data=healthy.model_dump()
                )
            ],
        ),
    )
    escalate = FakeArch(
        "v2_single_agent", _diag("v2_single_agent", "payment-service", "latency", 0.85)
    )
    router = AdaptiveRouter(cheap, escalate)
    diag = await router.investigate(Incident(incident_id="t", description="d"))
    assert escalate.called is True
    assert "insufficient evidence" in diag.evidence[-1].observation
