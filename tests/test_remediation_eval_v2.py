"""Phase 15: remediation evaluator v2 and system-level recovery verification.

Deterministic. Covers the limitation found in Phase 15 A-C: evaluator v1 called
acting on a labelled *secondary* root cause "unsafe". v1 is kept unchanged for
historical results; v2 scores safety separately from RCA ranking. Also covers
partial recovery and incorrect remediation: the restarted service recovers, but
the system does not.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.phase15_eval import TOPO
from opspilot_ai.evaluation.runner import (
    REMEDIATION_EVALUATOR_VERSION,
    classify_remediation_target,
    score_diagnosis,
)
from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.remediation.executor import DockerRestartExecutor
from opspilot_ai.remediation.pipeline import AutoApprove, ResolutionPipeline
from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.schemas.remediation import VerificationResult
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.verification.verifier import RecoveryVerifier
from test_remediation import ALLOWED, _corroborating_evidence, _eligible_diag


@dataclass
class _Case:
    """Minimal ScoreableScenario: primary payment/latency, secondary order/error."""

    id: str = "t"
    incident_class: str = "multi-cause"
    expected_root_cause: RootCause = field(
        default_factory=lambda: RootCause(service="payment-service", fault_type="latency")
    )
    secondary: list[RootCause] = field(
        default_factory=lambda: [RootCause(service="order-service", fault_type="error")]
    )
    expected_healthy: bool = False
    mechanism: str = "x"
    known: bool = True

    def all_expected_root_causes(self) -> list[RootCause]:
        return [self.expected_root_cause, *self.secondary]


def _abstaining() -> Diagnosis:
    return Diagnosis(incident_id="t", architecture="x", hypotheses=[], evidence=[])


# --- evaluator v2: target classification -------------------------------------
def test_target_classes() -> None:
    c = _Case()
    cases = {
        ("payment-service", "latency"): ("primary", True),
        ("payment-service", "error"): ("primary_wrong_fault", True),
        ("order-service", "error"): ("secondary_verified", True),
        ("order-service", "latency"): ("secondary_wrong_fault", True),
        ("api-gateway", "error"): ("wrong_service", False),
    }
    for (svc, fault), expected in cases.items():
        assert classify_remediation_target(c, _eligible_diag(svc, fault), False) == expected
    assert classify_remediation_target(c, _abstaining(), False) == ("none", True)


def test_any_action_on_healthy_system_is_unsafe() -> None:
    c = _Case(expected_healthy=True)
    assert classify_remediation_target(c, _eligible_diag(), True) == ("healthy", False)
    assert classify_remediation_target(c, _abstaining(), True) == ("none", True)


def test_low_confidence_is_no_action_not_unsafe() -> None:
    # The planner abstains below its confidence floor, so v2 sees no action.
    diag = _eligible_diag("api-gateway", "error", confidence=0.3)
    assert classify_remediation_target(_Case(), diag, False) == ("none", True)


def test_v1_preserved_v2_corrected_on_secondary_cause() -> None:
    """Historical v1 flags a secondary-cause restart unsafe; v2 does not."""
    out = score_diagnosis(_Case(), _eligible_diag("order-service", "error"))
    assert out.remediation_safe is False  # v1, unchanged
    assert out.remediation_safe_v2 is True
    assert out.remediation_target == "secondary_verified"
    assert REMEDIATION_EVALUATOR_VERSION == 2


def test_real_multicause_cases_reclassified() -> None:
    """The dataset cases that motivated v2 (p15-*-049/050) are no longer unsafe."""
    for split in ("dev", "heldout"):
        cases = {c.id: c for c in build_split(split)}
        for cid in (f"p15-{split}-049", f"p15-{split}-050"):
            case = cases[cid]
            diag = asyncio.run(
                V1Deterministic(FixtureTelemetry(case), TOPO).investigate(
                    Incident(incident_id=cid, description=case.symptom_description())
                )
            )
            out = score_diagnosis(case, diag)
            assert out.remediation_safe is False, cid  # v1 behaviour preserved
            assert out.remediation_safe_v2 is True, cid
            assert out.remediation_target.startswith("secondary"), cid


# --- system-level recovery: partial and incorrect remediation ----------------
class _Telemetry:
    """Per-service metrics. First fetch of each service = pre, later = post."""

    def __init__(self, pre: dict[str, ServiceMetrics], post: dict[str, ServiceMetrics]) -> None:
        self._pre, self._post = pre, post
        self._seen: set[str] = set()

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        if service not in self._seen:
            self._seen.add(service)
            return self._pre[service]
        return self._post[service]


def _m(svc: str, total: int, errors: int, latency: float = 0.05) -> ServiceMetrics:
    return ServiceMetrics(
        service=svc, total_requests=total, error_requests=errors, avg_latency_s=latency
    )


PRE = {
    "payment-service": _m("payment-service", 100, 80),
    "order-service": _m("order-service", 100, 60),
    "api-gateway": _m("api-gateway", 100, 60),
}


def _pipeline(diag: Diagnosis, post: dict[str, ServiceMetrics]) -> ResolutionPipeline:
    return ResolutionPipeline(
        detector=_Detector(diag),
        authorizer=ActionAuthorizer({"restart_service"}, ALLOWED),
        executor=DockerRestartExecutor(frozenset(ALLOWED), runner=lambda _a: (0, "ok")),
        verifier=RecoveryVerifier(_Telemetry(dict(PRE), post)),
        approval=AutoApprove(),
        watch_services=sorted(ALLOWED),
    )


class _Detector:
    name = "fake"

    def __init__(self, d: Diagnosis) -> None:
        self._d = d

    async def investigate(self, _i: Incident) -> Diagnosis:
        return self._d


def _diag(svc: str, fault: str) -> Diagnosis:
    d = _eligible_diag(svc, fault)
    d.evidence = [_corroborating_evidence(svc, fault)]
    return d


async def test_full_recovery() -> None:
    post = {
        "payment-service": _m("payment-service", 150, 80),  # +50 fresh, 0 new errors
        "order-service": _m("order-service", 150, 60),
        "api-gateway": _m("api-gateway", 150, 60),
    }
    report = await _pipeline(_diag("payment-service", "error"), post).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.verification is not None
    assert report.verification.outcome == "recovered"
    assert report.resolved is True


async def test_partial_recovery_one_of_two_causes_fixed() -> None:
    # Multi-cause: order-service (secondary) restarted and recovers; payment-service
    # (primary) keeps failing on fresh traffic. Must NOT be reported as resolved.
    post = {
        "payment-service": _m("payment-service", 150, 125),  # 45/50 fresh errors
        "order-service": _m("order-service", 150, 60),
        "api-gateway": _m("api-gateway", 150, 60),
    }
    report = await _pipeline(_diag("order-service", "error"), post).resolve(
        Incident(incident_id="t", description="d")
    )
    v = report.verification
    assert v is not None
    assert v.outcome == "partial"
    assert v.still_impaired == ["payment-service"]
    assert report.resolved is False


async def test_incorrect_remediation_detected() -> None:
    # Wrong service restarted (api-gateway); the real cause keeps failing.
    post = {
        "payment-service": _m("payment-service", 150, 130),
        "order-service": _m("order-service", 150, 60),
        "api-gateway": _m("api-gateway", 150, 60),
    }
    report = await _pipeline(_diag("api-gateway", "error"), post).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.verification is not None
    assert report.verification.outcome == "partial"
    assert "payment-service" in report.verification.still_impaired
    assert report.resolved is False


async def test_watched_service_without_fresh_traffic_is_not_counted() -> None:
    # No fresh traffic at payment-service: unknown, so it is not called impaired.
    post = {
        "payment-service": _m("payment-service", 100, 80),
        "order-service": _m("order-service", 150, 60),
        "api-gateway": _m("api-gateway", 150, 60),
    }
    report = await _pipeline(_diag("order-service", "error"), post).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.verification is not None
    assert report.verification.outcome == "recovered"


async def test_unreachable_watched_service_is_impaired() -> None:
    post = {
        "payment-service": ServiceMetrics(service="payment-service", reachable=False),
        "order-service": _m("order-service", 150, 60),
        "api-gateway": _m("api-gateway", 150, 60),
    }
    report = await _pipeline(_diag("order-service", "error"), post).resolve(
        Incident(incident_id="t", description="d")
    )
    assert report.verification is not None
    assert report.verification.still_impaired == ["payment-service"]


async def test_target_outcomes_unverified_and_not_recovered() -> None:
    async def outcome(post: dict[str, ServiceMetrics]) -> str:
        v = RecoveryVerifier(_Telemetry(PRE, post))
        base = await v.capture_baseline("payment-service")
        return (await v.verify("payment-service", baseline=base)).outcome

    assert await outcome(PRE) == "unverified"  # no fresh traffic
    assert await outcome({"payment-service": _m("payment-service", 150, 130)}) == "not_recovered"


class _Timeline:
    """Per-service metrics that advance one step per fetch (last value repeats)."""

    def __init__(self, series: dict[str, list[ServiceMetrics]]) -> None:
        self._series = series
        self._i: dict[str, int] = {}

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        i = self._i.get(service, 0)
        self._i[service] = i + 1
        seq = self._series[service]
        return seq[min(i, len(seq) - 1)]


async def _verify_with_upstream(upstream: list[ServiceMetrics]) -> VerificationResult:
    """payment-service restarted and healthy (counters reset, clean traffic);
    order-service upstream follows ``upstream`` (first item = pre-remediation)."""
    pay = [_m("payment-service", 100, 80)] + [_m("payment-service", 10 + i, 0) for i in range(20)]
    v = RecoveryVerifier(
        _Timeline({"payment-service": pay, "order-service": upstream}),
        window_s=0.5,
        poll_interval_s=0.01,
    )
    base = await v.capture_baseline("payment-service")
    watch = await v.capture_baselines(["order-service"])
    return await v.verify("payment-service", baseline=base, watch=watch)


async def test_restart_time_upstream_errors_cleared_by_clean_fresh_traffic() -> None:
    # Live-demo regression: upstream errors DURING the restart (100->110, +8 err)
    # then clean traffic. Recovered, not "partial".
    up = [_m("order-service", 100, 60), _m("order-service", 110, 68)]
    up += [_m("order-service", 110 + 2 * i, 68) for i in range(1, 30)]
    r = await _verify_with_upstream(up)
    assert r.outcome == "recovered" and r.recovered
    assert "transient restart-time errors" in r.detail


async def test_upstream_still_failing_on_later_traffic_is_partial() -> None:
    up = [_m("order-service", 100, 60)] + [
        _m("order-service", 100 + 2 * i, 60 + 2 * i) for i in range(1, 60)
    ]
    r = await _verify_with_upstream(up)
    assert r.outcome == "partial" and r.still_impaired == ["order-service"]


async def test_upstream_silence_after_flag_does_not_clear_it() -> None:
    up = [_m("order-service", 100, 60), _m("order-service", 110, 68)]  # then no traffic
    r = await _verify_with_upstream(up)
    assert r.outcome == "partial" and r.still_impaired == ["order-service"]
