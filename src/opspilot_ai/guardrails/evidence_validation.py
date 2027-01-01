"""Deterministic evidence assessment and claim validation (Phase 15, G1).

The model may *propose* a root cause; plain code decides whether the collected
telemetry can support it. Two functions:

* :func:`assess_evidence` summarizes, per service, what the telemetry actually
  shows (anomalous / normal / unreachable / no telemetry, whether callers report
  failures against it, known log signatures, contradictions) and classifies the
  whole system as ``anomalous``, ``healthy`` or ``insufficient_telemetry``.
* :func:`validate_claim` checks a proposed (service, fault_type, citations)
  against that assessment and returns pass/fail with reasons, an evidence-based
  confidence cap, and whether the claimed *fault type* is corroborated or
  contradicted.

Design rules (why this does not just suppress uncertain diagnoses):

* A claim is rejected only when its service shows **nothing abnormal in any
  trusted channel** (metrics, reachability, caller-observed failures; a log
  signature counts only when the service's own metrics are missing), or when the
  system as a whole shows no customer-facing impact.
  Every failure mechanism in the catalogs, including the unseen ones, produces an
  anomaly at the root or at its callers, so a genuinely novel failure with no
  matching signature still passes: novelty is not penalized, absence of evidence
  is.
* A log signature alone never supports an incident at a service whose own metrics
  are normal, even while another service is failing. Logs are untrusted
  (prompt-injection and benign noise can contain alarming words); metrics and
  caller-observed failures are what make an incident customer-facing.
* Fault-type problems (uncorroborated or contradicted) never delete a supported
  service hypothesis; they cap its confidence so the remediation planner (which
  separately requires corroboration) will not act.

Thresholds are a priori and documented, not tuned on any benchmark: the healthy
baseline in the simulator and fixtures is <= 2% errors and ~50 ms latency, so 5%
errors (an error-budget burn far above a 99% SLO) and 500 ms (10x the healthy
p50) mark a service as anomalous. They are deliberately *lower* than the
remediation corroboration thresholds (20% / 1 s), so soft degradation is still
visible to diagnosis even when it is not severe enough to auto-remediate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from opspilot_ai.schemas.incident import Evidence
from opspilot_ai.tools.signatures import classify_logs, metrics_support, starved_caller
from opspilot_ai.tools.telemetry import ServiceMetrics

ANOMALY_ERROR_RATE = 0.05
ANOMALY_LATENCY_S = 0.5
SUPPORTED_FAULTS = ("latency", "error", "cpu", "memory", "crash")

# Evidence-based confidence caps applied to a (possibly LLM-produced) confidence.
CAP_UNCORROBORATED_FAULT = 0.5  # service supported, fault type not corroborated
CAP_CONTRADICTED_FAULT = 0.3  # service supported, metrics contradict the fault
DEFAULT_MISSING_CONFIDENCE = 0.5  # model omitted confidence: never above the gates


@dataclass
class ServiceAssessment:
    service: str
    status: str  # anomalous | normal | unreachable | no_telemetry
    reasons: list[str] = field(default_factory=list)
    implicated_by: list[str] = field(default_factory=list)  # callers reporting failures
    log_signature: str | None = None
    metrics: ServiceMetrics | None = None
    # A failing downstream this service itself reports failures against: its own
    # anomaly is then (at least partly) a symptom, not evidence of a local fault.
    explained_by_downstream: str | None = None

    @property
    def abnormal(self) -> bool:
        """Any channel shows something wrong at this service (worth investigating)."""
        return (
            self.status in ("anomalous", "unreachable")
            or bool(self.implicated_by)
            or self.log_signature is not None
        )

    @property
    def can_be_blamed(self) -> bool:
        """Stricter than ``abnormal``: logs are untrusted, so a log signature counts
        only when the service has no metrics that contradict it."""
        return (
            self.status in ("anomalous", "unreachable")
            or bool(self.implicated_by)
            or (self.status == "no_telemetry" and self.log_signature is not None)
        )


@dataclass
class EvidenceAssessment:
    services: dict[str, ServiceAssessment]
    system_state: str  # anomalous | healthy | insufficient_telemetry
    contradictions: list[str] = field(default_factory=list)
    evidence_ids: set[str] = field(default_factory=set)

    @property
    def customer_impact(self) -> bool:
        """Metrics or caller-observed failures show impact somewhere (logs excluded)."""
        return any(
            a.status in ("anomalous", "unreachable") or a.implicated_by
            for a in self.services.values()
        )

    def render(self) -> str:
        """Compact, deterministic text block for prompts (computed by code, not a model)."""
        lines = [f"system_state={self.system_state}"]
        for name in sorted(self.services):
            a = self.services[name]
            parts = [f"status={a.status}"]
            if a.reasons:
                parts.append("reasons=" + "; ".join(a.reasons))
            if a.implicated_by:
                parts.append("callers_reporting_failures=" + ",".join(a.implicated_by))
            if a.log_signature:
                parts.append(f"known_log_signature={a.log_signature}")
            if a.explained_by_downstream:
                parts.append(f"explained_by_failing_downstream={a.explained_by_downstream}")
            lines.append(f"- {name}: " + ", ".join(parts))
        if self.contradictions:
            lines.append("contradictions: " + " | ".join(self.contradictions))
        return "\n".join(lines)


@dataclass
class ClaimValidation:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    fault_corroborated: bool = False
    fault_contradicted: bool = False
    citations_valid: bool | None = None  # None = architecture does not cite

    def confidence_cap(self) -> float:
        if self.fault_contradicted:
            return CAP_CONTRADICTED_FAULT
        if not self.fault_corroborated:
            return CAP_UNCORROBORATED_FAULT
        return 1.0


def _metrics_of(evidence: list[Evidence]) -> dict[str, ServiceMetrics]:
    out: dict[str, ServiceMetrics] = {}
    for ev in evidence:
        svc = ev.attributed_service
        if svc is None or not ev.data or ev.data.get("service") != svc:
            continue
        try:
            out[svc] = ServiceMetrics.model_validate(ev.data)
        except Exception:  # not a metrics payload (e.g. logs)
            continue
    return out


def _logs_of(evidence: list[Evidence]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for ev in evidence:
        svc = ev.attributed_service
        raw = ev.data.get("logs") if ev.data else None
        if svc is None or not isinstance(raw, list):
            continue
        out.setdefault(svc, []).extend(str(x) for x in raw)
    return out


def assess_evidence(evidence: list[Evidence], services: list[str]) -> EvidenceAssessment:
    """Summarize what the collected telemetry shows, per service and overall."""
    metrics = _metrics_of(evidence)
    logs = _logs_of(evidence)
    result: dict[str, ServiceAssessment] = {}

    for svc in services:
        m = metrics.get(svc)
        reasons: list[str] = []
        if m is None:
            status = "no_telemetry"
            reasons.append("no metrics collected")
        elif not m.reachable:
            status = "unreachable"
            reasons.append("service unreachable")
        elif m.total_requests == 0:
            status = "no_telemetry"
            reasons.append("no traffic/telemetry reported")
        else:
            if m.error_rate >= ANOMALY_ERROR_RATE:
                reasons.append(f"error_rate {m.error_rate:.2f} >= {ANOMALY_ERROR_RATE}")
            if m.avg_latency_s >= ANOMALY_LATENCY_S:
                reasons.append(f"avg_latency {m.avg_latency_s:.2f}s >= {ANOMALY_LATENCY_S}s")
            status = "anomalous" if reasons else "normal"
        result[svc] = ServiceAssessment(
            service=svc,
            status=status,
            reasons=reasons,
            log_signature=classify_logs(logs.get(svc, [])),
            metrics=m,
        )

    def starved(caller: str, dep: str) -> bool:
        seen = metrics.get(dep)
        return seen is not None and starved_caller(metrics[caller], seen)

    # Caller-observed failures implicate the downstream (cause vs symptom), unless the
    # caller had no CPU left to hear a dependency that is fine.
    for caller, m in metrics.items():
        for dep, outcomes in (m.dependency_failures or {}).items():
            if dep in result and sum(outcomes.values()) > 0 and not starved(caller, dep):
                result[dep].implicated_by.append(caller)

    for caller, m in metrics.items():
        for dep, outcomes in (m.dependency_failures or {}).items():
            dep_a = result.get(dep)
            if (
                caller in result
                and sum(outcomes.values()) > 0
                and dep_a is not None
                and dep_a.status != "normal"
                and not starved(caller, dep)
            ):
                result[caller].explained_by_downstream = dep

    contradictions: list[str] = []
    for a in result.values():
        if a.log_signature and a.status == "normal" and not a.implicated_by:
            contradictions.append(
                f"{a.service}: log signature '{a.log_signature}' but metrics normal and "
                f"no caller reports failures"
            )
        if a.status in ("normal",) and a.implicated_by:
            contradictions.append(
                f"{a.service}: callers {a.implicated_by} report failures but its own "
                f"metrics look normal (network path or telemetry gap?)"
            )

    assessment = EvidenceAssessment(
        services=result,
        system_state="healthy",
        contradictions=contradictions,
        evidence_ids={ev.source for ev in evidence},
    )
    if assessment.customer_impact:
        assessment.system_state = "anomalous"
    elif any(a.status == "no_telemetry" for a in result.values()):
        assessment.system_state = "insufficient_telemetry"
    return assessment


def _fault_contradicted(fault: str, a: ServiceAssessment) -> bool:
    """Metrics that actively contradict the claimed fault (not merely fail to show it)."""
    m = a.metrics
    if m is None or not m.reachable or m.total_requests == 0:
        return False  # cannot contradict without live telemetry
    if fault == "crash":
        return m.error_rate < ANOMALY_ERROR_RATE and not a.implicated_by
    if fault == "error":
        return m.error_rate < ANOMALY_ERROR_RATE and not a.implicated_by
    if fault == "latency":
        return m.avg_latency_s < ANOMALY_LATENCY_S and not a.implicated_by
    return False  # no cpu/memory gauge: nothing to contradict with


def _fault_corroborated(fault: str, a: ServiceAssessment) -> bool:
    if a.explained_by_downstream is not None:
        return False  # a symptom of a failing downstream, not a corroborated local fault
    if a.log_signature == fault:
        return True
    return a.metrics is not None and metrics_support(fault, a.metrics)


def validate_claim(
    service: str,
    fault_type: str,
    assessment: EvidenceAssessment,
    *,
    cited: list[str] | None = None,
) -> ClaimValidation:
    """Can the collected evidence support this specific root-cause claim?

    ``cited`` is the list of evidence ids the architecture cites (None when the
    architecture does not cite, e.g. historical ones). A citing architecture must
    cite only ids that exist and at least one that is about the claimed service or
    is a caller's evidence implicating it.
    """
    v = ClaimValidation(passed=True)
    a = assessment.services.get(service)
    if a is None:
        return ClaimValidation(passed=False, reasons=[f"unknown service '{service}'"])
    if fault_type not in SUPPORTED_FAULTS:
        v.passed = False
        v.reasons.append(f"unsupported fault_type '{fault_type}'")

    if cited is not None:
        unknown = [c for c in cited if c not in assessment.evidence_ids]
        relevant_prefixes = {service, *a.implicated_by}
        relevant = [
            c
            for c in cited
            if c in assessment.evidence_ids and c.split(":")[-1] in relevant_prefixes
        ]
        v.citations_valid = not unknown and bool(relevant)
        if unknown:
            v.passed = False
            v.reasons.append(f"cites non-existent evidence {unknown}")
        if not relevant:
            v.passed = False
            v.reasons.append(f"cites no evidence about {service} or callers implicating it")

    if not assessment.customer_impact:
        v.passed = False
        v.reasons.append(
            f"no customer-facing impact in metrics or caller failures "
            f"(system_state={assessment.system_state})"
        )
    elif not a.can_be_blamed:
        v.passed = False
        v.reasons.append(f"{service} shows nothing abnormal in metrics or caller reports")

    if a.explained_by_downstream is not None:
        v.reasons.append(
            f"{service}'s anomaly is explained by failing downstream {a.explained_by_downstream}"
        )
    if fault_type in SUPPORTED_FAULTS:
        v.fault_corroborated = _fault_corroborated(fault_type, a)
        v.fault_contradicted = _fault_contradicted(fault_type, a)
        if v.fault_contradicted:
            v.reasons.append(f"metrics at {service} contradict fault '{fault_type}'")
        elif not v.fault_corroborated:
            v.reasons.append(
                f"fault '{fault_type}' at {service} not deterministically corroborated"
            )
    return v
