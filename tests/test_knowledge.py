"""Tests for runbook retrieval (Knowledge agent) and pipeline surfacing."""

from __future__ import annotations

from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.knowledge.runbooks import Runbook, RunbookLibrary, default_runbooks
from opspilot_ai.remediation.executor import DockerRestartExecutor
from opspilot_ai.remediation.pipeline import AutoApprove, ResolutionPipeline
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.verification.verifier import RecoveryVerifier

ALLOWED = {"payment-service", "order-service", "api-gateway"}


def test_retrieve_by_fault_type() -> None:
    lib = default_runbooks()
    assert lib.retrieve("latency", "payment slow").id == "rb-latency"  # type: ignore[union-attr]
    assert lib.retrieve("crash", "order unreachable").id == "rb-crash"  # type: ignore[union-attr]
    assert lib.retrieve("error", "bad deploy 503").id == "rb-error"  # type: ignore[union-attr]


def test_keyword_scoring_breaks_ties() -> None:
    lib = RunbookLibrary(
        [
            Runbook(id="a", title="A", fault_types=["x"], keywords=["slow", "timeout"]),
            Runbook(id="b", title="B", fault_types=["x"], keywords=["memory"]),
        ]
    )
    # Same fault class, but the query terms favour runbook "a".
    assert lib.retrieve("x", "service is slow with timeout").id == "a"  # type: ignore[union-attr]


def test_no_match_returns_none() -> None:
    lib = RunbookLibrary(
        [Runbook(id="only", title="t", fault_types=["latency"], keywords=["slow"])]
    )
    assert lib.retrieve("cpu", "") is None


class _FakeDetector:
    name = "fake"

    async def investigate(self, _incident: Incident) -> Diagnosis:
        return Diagnosis(
            incident_id="t",
            architecture="fake",
            hypotheses=[
                Hypothesis(
                    service="payment-service",
                    fault_type="latency",
                    confidence=0.9,
                    rationale="slow",
                )
            ],
            evidence=[Evidence(source="metrics:payment-service", observation="slow")],
        )


class _FakeTelemetry:
    async def fetch_metrics(self, _service: str) -> ServiceMetrics:
        return ServiceMetrics(
            service="payment-service", total_requests=5, avg_latency_s=0.05
        )


async def test_pipeline_surfaces_runbook() -> None:
    pipeline = ResolutionPipeline(
        detector=_FakeDetector(),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_FakeTelemetry()),
        approval=AutoApprove(),
        runbooks=default_runbooks(),
    )
    report = await pipeline.resolve(Incident(incident_id="t", description="d"))
    steps = {e.step: e.detail for e in report.audit}
    assert "runbook" in steps
    assert "rb-latency" in steps["runbook"]
