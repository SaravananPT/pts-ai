"""Evidence-based adaptive router (Phase 15). The tier is chosen from deterministic
evidence, not from a model's self-reported confidence alone.

The earlier routers (``router.py``) are kept unchanged for comparison. They
escalate on the V1 probe's confidence plus corroboration. This router first runs
a **deterministic evidence assessment** (the same one the v4e/v5e gate uses), then:

1. ``system_state == healthy`` → answer HEALTHY with **0 LLM calls**. An alarming log
   line does not change this: the gate rejects every claim made without customer
   impact, so a model could not change the answer either. The line is still reported.
2. A V1+ (log-rules) probe that is confident, corroborated, passes the gate and names
   the **only** independent abnormal service is *confirmed*. It is accepted with 0 LLM
   calls, unless that service wrote logs the rules do not recognise. Metrics alone say
   "slow", not why, so then one LLM call reads the logs (**mid**). If its answer does
   not fit the evidence, the confirmed probe answer stands. If the LLM is down, the
   probe answer is shown as unconfirmed and nothing is acted on.
3. Everything else gets one LLM call first. Its answer is accepted if the evidence
   supports it (:func:`supported_by_evidence`); otherwise the router escalates once to
   **heavy** (v4e: parallel specialists + critic + gate; or v5e distributed).

An accepted answer whose fault type only the LLM saw keeps a confidence below the
remediation threshold: it is shown to the engineer but never triggers an action.

The decision function :func:`decide_route` is pure and deterministic, so routing
accuracy is evaluated offline without any LLM (``evaluation/routing_eval.py``).
Budget: at most one probe, one mid call, and one heavy run (whose own budget,
``max_llm_calls``, comes from its profile).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.guardrails.evidence_validation import (
    ANOMALY_ERROR_RATE,
    ANOMALY_LATENCY_S,
    EvidenceAssessment,
    assess_evidence,
    validate_claim,
)
from opspilot_ai.logging import get_logger
from opspilot_ai.remediation.planner import evidence_corroborates
from opspilot_ai.schemas.incident import (
    Diagnosis,
    DiagnosisStatus,
    Evidence,
    Hypothesis,
    Incident,
    Verdict,
)
from opspilot_ai.tools.signatures import log_faults, metrics_support, unexplained_lines
from opspilot_ai.tools.topology import Topology

TIER_HEALTHY = "deterministic_healthy"
TIER_PROBE = "deterministic_probe"
TIER_NO_DATA = "no_data"
TIER_MID = "mid"
TIER_HEAVY = "heavy"


@dataclass(frozen=True)
class RouteDecision:
    tier: str
    reason: str
    # The free rules already have a good answer; the LLM is only asked to improve it.
    probe_confirmed: bool = False


def root_candidates(assessment: EvidenceAssessment) -> list[str]:
    """Abnormal services whose state is NOT explained by a failing downstream."""
    return sorted(
        name
        for name, a in assessment.services.items()
        if a.abnormal and not a.explained_by_downstream
    )


def _logs(service: str, evidence: list[Evidence]) -> list[str]:
    lines: list[str] = []
    for e in evidence:
        raw = e.data.get("logs") if e.attributed_service == service else None
        if isinstance(raw, list):
            lines += [str(line) for line in raw]
    return lines


def unfamiliar_logs(service: str, assessment: EvidenceAssessment, evidence: list[Evidence]) -> bool:
    """Did this running service write something the rules cannot explain? True when no
    line is recognised, when recognised lines disagree, or when other lines stand beside
    them: one known phrase must not vouch for the rest."""
    if assessment.services[service].status == "unreachable":
        return False
    logs = _logs(service, evidence)
    return bool(logs) and (len(log_faults(logs)) != 1 or bool(unexplained_lines(logs)))


def second_suspects(assessment: EvidenceAssessment, evidence: list[Evidence]) -> list[str]:
    """Callers of a failing service that also show trouble of their own: more errors than
    failed calls, slow although no call timed out, or logs about something else."""
    found = []
    for name, a in assessment.services.items():
        m = a.metrics
        if a.explained_by_downstream is None or m is None or not m.total_requests:
            continue
        outcomes = {o for failed in m.dependency_failures.values() for o in failed}
        extra_errors = m.error_requests - sum(m.failing_dep_totals().values())
        if (
            extra_errors >= ANOMALY_ERROR_RATE * m.total_requests
            or (m.avg_latency_s >= ANOMALY_LATENCY_S and "timeout" not in outcomes)
            or unexplained_lines(_logs(name, evidence))
        ):
            found.append(name)
    return sorted(found)


def supported_by_evidence(top: Hypothesis | None, assessment: EvidenceAssessment) -> bool:
    """May one LLM answer stand without the agent team? It must name an independent
    abnormal service, pass the gate, and not be contradicted by that service's metrics."""
    if top is None or top.service not in root_candidates(assessment):
        return False
    if top.fault_type == "crash" and assessment.services[top.service].status == "anomalous":
        return False  # it is still answering requests, so it has not crashed
    check = validate_claim(top.service, top.fault_type, assessment)
    return check.passed and not check.fault_contradicted


def decide_route(
    assessment: EvidenceAssessment,
    probe: Diagnosis | None,
    *,
    evidence: list[Evidence] | None = None,
    confidence_threshold: float = 0.7,
    has_mid: bool = True,
) -> RouteDecision:
    """Pure routing decision. ``probe`` is None when the probe was not run (healthy).
    ``evidence`` carries the logs; without it every log counts as familiar."""
    if assessment.system_state == "healthy":
        note = "; ".join(assessment.contradictions)
        return RouteDecision(TIER_HEALTHY, "no customer impact" + (f" ({note})" if note else ""))
    candidates = root_candidates(assessment)
    if assessment.system_state == "insufficient_telemetry":
        return RouteDecision(TIER_HEAVY, "insufficient telemetry")
    unclear = TIER_MID if has_mid else TIER_HEAVY
    if assessment.contradictions:
        return RouteDecision(unclear, f"{len(assessment.contradictions)} contradiction(s)")
    if len(candidates) > 1:
        return RouteDecision(unclear, f"{len(candidates)} independent root candidates")
    top = probe.top_hypothesis if probe is not None else None
    if top is not None:
        confident = top.fault_type != "unknown" and top.confidence >= confidence_threshold
        corroborated = evidence_corroborates(top, probe.evidence if probe else [])
        gate = validate_claim(top.service, top.fault_type, assessment)
        if confident and corroborated and gate.passed and candidates == [top.service]:
            if has_mid and unfamiliar_logs(top.service, assessment, evidence or []):
                # Only metrics make the rules' answer good enough to fall back on: a
                # label taken from a log line is exactly what is in doubt here.
                metrics = assessment.services[top.service].metrics
                solid = metrics is not None and metrics_support(top.fault_type, metrics)
                return RouteDecision(
                    TIER_MID, f"{top.service} wrote logs the rules do not recognise", solid
                )
            return RouteDecision(TIER_PROBE, f"probe confirmed {top.service}/{top.fault_type}")
    return RouteDecision(unclear, "single candidate, probe not confirmed")


class EvidenceRouter(Architecture):
    name = "evidence_router"

    def __init__(
        self,
        telemetry: TelemetrySource,
        topology: Topology,
        probe: Architecture,
        heavy: Architecture,
        *,
        mid: Architecture | None = None,
        confidence_threshold: float = 0.7,
    ) -> None:
        self._telemetry = telemetry
        self._topology = topology
        self._probe = probe
        self._mid = mid
        self._heavy = heavy
        self._threshold = confidence_threshold
        self.last_decision: RouteDecision | None = None

    async def investigate(self, incident: Incident) -> Diagnosis:
        start = time.perf_counter()
        diag = await self._investigate(incident)
        diag.latency_s = time.perf_counter() - start  # what the user waited, all tiers included
        return diag

    async def _investigate(self, incident: Incident) -> Diagnosis:
        _, _, evidence, tool_calls = await collect_initial_evidence(
            self._telemetry, self._topology, with_ids=False
        )
        assessment = assess_evidence(evidence, self._topology.names())

        blind = [e.service for e in evidence if e.service and e.data.get("unreadable")]
        idle = not any(
            e.data.get("total_requests")
            for e in evidence
            if (e.source or "").startswith("metrics:")
        )
        if (blind or idle) and not root_candidates(assessment):
            # Nothing looks wrong in what we can see, but we cannot see everything. No
            # model can fix missing data, so do not pay one to guess.
            reason = (
                f"cannot read metrics from: {', '.join(blind)}"
                if blind
                else "no requests seen in the measured period, so health cannot be judged"
            )
            self.last_decision = RouteDecision(TIER_NO_DATA, reason)
            return Diagnosis(
                incident_id=incident.incident_id,
                architecture=f"{self.name}->{TIER_NO_DATA}",
                evidence=evidence,
                status=DiagnosisStatus.INCONCLUSIVE,
                verdict=Verdict.INSUFFICIENT_EVIDENCE,
                abstention_reason=reason,
                tool_calls=tool_calls,
            )

        probe: Diagnosis | None = None
        if assessment.system_state != "healthy":
            probe = await self._probe.investigate(incident)
        decision = decide_route(
            assessment,
            probe,
            evidence=evidence,
            confidence_threshold=self._threshold,
            has_mid=self._mid is not None,
        )
        self.last_decision = decision

        if decision.tier == TIER_HEALTHY:
            diag = Diagnosis(
                incident_id=incident.incident_id,
                architecture=f"{self.name}->{TIER_HEALTHY}",
                evidence=evidence,
                verdict=Verdict.HEALTHY,
                abstention_reason="deterministic assessment: " + decision.reason,
                tool_calls=tool_calls,
            )
        elif decision.tier == TIER_PROBE:
            assert probe is not None
            diag = self._confirmed(probe)
            diag.tool_calls += tool_calls
        elif decision.probe_confirmed:
            assert probe is not None and self._mid is not None
            try:
                mid = await self._mid.investigate(incident)
            except Exception as exc:  # unread logs mean the cause is not certain: do not act
                diag = self._degraded(incident, probe, evidence, type(exc).__name__)
                _fold(diag, probe)
            else:
                if supported_by_evidence(mid.top_hypothesis, assessment):
                    diag = self._accept_mid(mid, assessment)
                    _fold(diag, probe)
                else:
                    diag = self._confirmed(probe)
                    _fold(diag, mid)
            diag.tool_calls += tool_calls
        else:
            spent: list[Diagnosis] = []
            try:
                diag = await self._escalate(incident, decision, assessment, spent)
            except Exception as exc:  # provider outage, quota, timeout, agent failure
                diag = self._degraded(incident, probe, evidence, type(exc).__name__)
                for finished in spent:  # calls that did complete were still paid for
                    _fold(diag, finished)
            diag.tool_calls += tool_calls
            if probe is not None:
                _fold(diag, probe)

        named = diag.top_hypothesis.service if diag.top_hypothesis else None
        suspects = {*root_candidates(assessment), *second_suspects(assessment, evidence)}
        diag.also_check = sorted(suspects - {named})
        if top := diag.top_hypothesis:
            claim = validate_claim(top.service, top.fault_type, assessment)
            diag.cause_confirmed = claim.fault_corroborated and diag.degraded_reason is None
        diag.evidence.append(
            Evidence(source="router", observation=f"route={decision.tier}: {decision.reason}")
        )
        return diag

    def _confirmed(self, probe: Diagnosis) -> Diagnosis:
        probe.architecture = f"{self.name}->{self._probe.name}"
        probe.verdict = Verdict.INCIDENT
        return probe

    def _accept_mid(self, mid: Diagnosis, assessment: EvidenceAssessment) -> Diagnosis:
        top = mid.top_hypothesis
        assert top is not None
        cap = validate_claim(top.service, top.fault_type, assessment).confidence_cap()
        top.confidence = min(top.confidence, cap)
        mid.architecture = f"{self.name}->{self._mid.name if self._mid else TIER_MID}"
        mid.verdict = Verdict.INCIDENT
        return mid

    def _degraded(
        self,
        incident: Incident,
        probe: Diagnosis | None,
        evidence: list[Evidence],
        error: str,
    ) -> Diagnosis:
        """The AI is unavailable: give the on-call engineer what the free rules found,
        clearly marked as unconfirmed, instead of an error page."""
        get_logger("router").warning("router.degraded", error_type=error)
        reason = f"AI unavailable ({error}); this is the free rules' unconfirmed answer"
        return Diagnosis(
            incident_id=incident.incident_id,
            architecture=f"{self.name}->degraded",
            hypotheses=[h.model_copy() for h in probe.hypotheses] if probe else [],
            evidence=list(probe.evidence if probe else evidence),
            recommended_remediation=probe.recommended_remediation if probe else None,
            status=DiagnosisStatus.INCONCLUSIVE,
            verdict=Verdict.INSUFFICIENT_EVIDENCE,
            abstention_reason=reason,
            degraded_reason=reason,
        )

    async def _escalate(
        self,
        incident: Incident,
        decision: RouteDecision,
        assessment: EvidenceAssessment,
        spent: list[Diagnosis],
    ) -> Diagnosis:
        if decision.tier == TIER_MID and self._mid is not None:
            mid = await self._mid.investigate(incident)
            if supported_by_evidence(mid.top_hypothesis, assessment):
                return self._accept_mid(mid, assessment)
            # Mid answer unsupported by evidence: escalate once to heavy.
            spent.append(mid)
            heavy = await self._heavy.investigate(incident)
            heavy.architecture = f"{self.name}->{self._mid.name}->{self._heavy.name}"
            _fold(heavy, mid)
            return heavy
        heavy = await self._heavy.investigate(incident)
        heavy.architecture = f"{self.name}->{self._heavy.name}"
        return heavy


def _fold(into: Diagnosis, spent: Diagnosis) -> None:
    """Charge the cost of an earlier tier to the final diagnosis."""
    into.llm_calls += spent.llm_calls
    into.tokens += spent.tokens
    into.cost_usd += spent.cost_usd
    into.tool_calls += spent.tool_calls
