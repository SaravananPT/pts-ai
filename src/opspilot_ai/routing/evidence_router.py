"""Evidence-based adaptive router (Phase 15). The tier is chosen from deterministic
evidence, not from a model's self-reported confidence alone.

The earlier routers (``router.py``) are kept unchanged for comparison. They
escalate on the V1 probe's confidence plus corroboration. This router first runs
a **deterministic evidence assessment** (the same one the v4e/v5e gate uses), then:

1. ``system_state == healthy`` and no contradictions → answer HEALTHY with **0 LLM
   calls**. Healthy systems are the most common input and the main source of
   false positives.
2. A V1+ (log-rules) probe whose claim is confident, corroborated, passes the
   evidence gate, and is the **only** independent abnormal service, with no
   contradictions → accept it (0 LLM calls).
3. Otherwise escalate. The tier depends on *why*:
   * several independent root candidates, contradictions, or missing
     telemetry → **heavy** (v4e: parallel specialists + critic + gate; or v5e
     distributed);
   * a single candidate the probe could not confirm → **mid** (one LLM call),
     when a mid tier is configured. The mid answer is accepted only if the gate
     passes it AND corroborates its fault; otherwise the router escalates once
     more to heavy.

The decision function :func:`decide_route` is pure and deterministic, so routing
accuracy is evaluated offline without any LLM (``evaluation/routing_eval.py``).
Budget: at most one probe, one mid call, and one heavy run (whose own budget,
``max_llm_calls``, comes from its profile).
"""

from __future__ import annotations

from dataclasses import dataclass

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.guardrails.evidence_validation import (
    EvidenceAssessment,
    assess_evidence,
    validate_claim,
)
from opspilot_ai.logging import get_logger
from opspilot_ai.remediation.planner import evidence_corroborates
from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus, Evidence, Incident, Verdict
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


def root_candidates(assessment: EvidenceAssessment) -> list[str]:
    """Abnormal services whose state is NOT explained by a failing downstream."""
    return sorted(
        name
        for name, a in assessment.services.items()
        if a.abnormal and not a.explained_by_downstream
    )


def decide_route(
    assessment: EvidenceAssessment,
    probe: Diagnosis | None,
    *,
    confidence_threshold: float = 0.7,
    has_mid: bool = True,
) -> RouteDecision:
    """Pure routing decision. ``probe`` is None when the probe was not run (healthy)."""
    if assessment.system_state == "healthy" and not assessment.contradictions:
        return RouteDecision(TIER_HEALTHY, "no customer impact, no contradictions")
    candidates = root_candidates(assessment)
    if assessment.system_state == "insufficient_telemetry":
        return RouteDecision(TIER_HEAVY, "insufficient telemetry")
    if assessment.contradictions:
        return RouteDecision(TIER_HEAVY, f"{len(assessment.contradictions)} contradiction(s)")
    if len(candidates) > 1:
        return RouteDecision(TIER_HEAVY, f"{len(candidates)} independent root candidates")
    top = probe.top_hypothesis if probe is not None else None
    if top is not None:
        confident = top.fault_type != "unknown" and top.confidence >= confidence_threshold
        corroborated = evidence_corroborates(top, probe.evidence if probe else [])
        gate = validate_claim(top.service, top.fault_type, assessment)
        if confident and corroborated and gate.passed and candidates == [top.service]:
            return RouteDecision(TIER_PROBE, f"probe confirmed {top.service}/{top.fault_type}")
    if has_mid:
        return RouteDecision(TIER_MID, "single candidate, probe not confirmed")
    return RouteDecision(TIER_HEAVY, "single candidate, probe not confirmed (no mid tier)")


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
        if not (assessment.system_state == "healthy" and not assessment.contradictions):
            probe = await self._probe.investigate(incident)
        decision = decide_route(
            assessment, probe, confidence_threshold=self._threshold, has_mid=self._mid is not None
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
            diag = probe
            diag.architecture = f"{self.name}->{self._probe.name}"
            diag.verdict = Verdict.INCIDENT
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
        diag.also_check = [s for s in root_candidates(assessment) if s != named]
        diag.evidence.append(
            Evidence(source="router", observation=f"route={decision.tier}: {decision.reason}")
        )
        return diag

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
            top = mid.top_hypothesis
            check = (
                validate_claim(top.service, top.fault_type, assessment) if top is not None else None
            )
            # Acceptance needs the fault CORROBORATED, not merely "passed": the gate
            # passes an uncorroborated claim with a confidence cap (fine for v4e's
            # final answer), but the router should not stop at a weak one-call answer.
            if check is not None and check.passed and check.fault_corroborated:
                mid.architecture = f"{self.name}->{self._mid.name}"
                return mid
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
