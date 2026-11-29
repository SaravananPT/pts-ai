"""Adaptive router — try cheap-and-deterministic first, escalate only if needed.

The project's thesis made executable: run V1 (free, ~ms). If V1 produces a
confident, non-"unknown" root cause, take it. Otherwise escalate to a more
capable (and more expensive) architecture. Simple, known incidents cost nothing;
LLM/multi-agent budget is spent only where V1 is out of its depth.

Cost/latency of the cheap probe is folded into the escalated result, so the
benchmark reflects the router's *true* end-to-end cost.
"""

from __future__ import annotations

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.remediation.planner import evidence_corroborates
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Incident


def _as_float(value: object) -> float:
    """Coerce an untyped evidence-``data`` value to float; 0.0 if not numeric."""
    return float(value) if isinstance(value, (int, float)) else 0.0


def _fold_probe_cost(escalated: Diagnosis, probe: Diagnosis) -> None:
    """Add the cheap probe's real cost into the escalated result — the router
    paid for both, so the benchmark must reflect the true end-to-end cost."""
    escalated.latency_s += probe.latency_s
    escalated.tool_calls += probe.tool_calls
    escalated.llm_calls += probe.llm_calls
    escalated.tokens += probe.tokens
    escalated.cost_usd += probe.cost_usd


class AdaptiveRouter(Architecture):
    name = "adaptive_router"

    def __init__(
        self,
        cheap: Architecture,
        escalate: Architecture,
        *,
        confidence_threshold: float = 0.7,
    ) -> None:
        self._cheap = cheap
        self._escalate = escalate
        self._threshold = confidence_threshold

    async def investigate(self, incident: Incident) -> Diagnosis:
        cheap = await self._cheap.investigate(incident)
        top = cheap.top_hypothesis

        # Keep the cheap result only when it is both confident AND its own evidence
        # supports it (P11-9). The evidence-sufficiency gate catches a *confidently
        # incorrect* probe whose claim its telemetry/logs do not back up.
        confident = (
            top is not None and top.fault_type != "unknown" and top.confidence >= self._threshold
        )
        sufficient = top is not None and evidence_corroborates(top, cheap.evidence)
        if confident and sufficient:
            assert top is not None
            cheap.architecture = f"router->{self._cheap.name}"
            cheap.evidence.append(
                Evidence(
                    source="router",
                    observation=(
                        f"handled by {self._cheap.name}: confidence "
                        f"{top.confidence:.2f} >= {self._threshold}, evidence-sufficient"
                    ),
                )
            )
            return cheap

        escalated = await self._escalate.investigate(incident)
        escalated.architecture = f"router->{self._escalate.name}"
        _fold_probe_cost(escalated, cheap)
        why = "low confidence" if not confident else "insufficient evidence"
        prior = f"{top.confidence:.2f}" if top else "none"
        escalated.evidence.append(
            Evidence(
                source="router",
                observation=(
                    f"escalated {self._cheap.name} ({why}, confidence {prior}) "
                    f"-> {self._escalate.name}"
                ),
            )
        )
        return escalated


class MultiTierRouter(Architecture):
    """Three-tier adaptive router: cheap probe -> mid OR heavy by complexity.

    The 2-tier :class:`AdaptiveRouter` escalates to a single fixed architecture.
    This router adds a cost-aware *tier selection*: after the free V1 probe, an
    incident that V1 can't confidently call is escalated to the **mid** tier
    (cheap LLM pipeline) when it looks simple, or the **heavy** tier (parallel +
    critic) only when it looks genuinely complex — so V4's cost is spent solely
    where cross-checking might actually help.

    This is a *hypothesis*, not an assumed improvement: Phase 10 measures whether
    it beats the 2-tier router on cost/accuracy. If it doesn't, it is documented
    as rejected — complexity is justified by evidence, not assumed (CLAUDE.md).
    """

    name = "multi_tier_router"

    def __init__(
        self,
        cheap: Architecture,
        mid: Architecture,
        heavy: Architecture,
        *,
        confidence_threshold: float = 0.7,
        complexity_threshold: int = 2,
        error_rate_threshold: float = 0.2,
        latency_threshold_s: float = 1.0,
    ) -> None:
        self._cheap = cheap
        self._mid = mid
        self._heavy = heavy
        self._threshold = confidence_threshold
        self._complexity_threshold = complexity_threshold
        self._error_threshold = error_rate_threshold
        self._latency_threshold = latency_threshold_s

    async def investigate(self, incident: Incident) -> Diagnosis:
        cheap = await self._cheap.investigate(incident)
        top = cheap.top_hypothesis

        confident = (
            top is not None and top.fault_type != "unknown" and top.confidence >= self._threshold
        )
        sufficient = top is not None and evidence_corroborates(top, cheap.evidence)
        if confident and sufficient:
            assert top is not None
            cheap.architecture = f"router->{self._cheap.name}"
            cheap.evidence.append(
                Evidence(
                    source="router",
                    observation=(
                        f"handled by {self._cheap.name}: confidence "
                        f"{top.confidence:.2f} >= {self._threshold}, evidence-sufficient"
                    ),
                )
            )
            return cheap

        complexity = self._complexity(cheap)
        target = self._heavy if complexity >= self._complexity_threshold else self._mid
        escalated = await target.investigate(incident)
        escalated.architecture = f"router->{target.name}"
        _fold_probe_cost(escalated, cheap)
        escalated.evidence.append(
            Evidence(
                source="router",
                observation=(
                    f"escalated to {target.name}: complexity {complexity} "
                    f"(threshold {self._complexity_threshold})"
                ),
            )
        )
        return escalated

    def _complexity(self, diag: Diagnosis) -> int:
        """Estimate incident complexity from the V1 probe's gathered evidence.

        Signals (all cheap, deterministic): how many services look anomalous
        (high errors/latency or unreachable), whether failures cascade across a
        dependency chain, and whether the probe found more than one candidate
        root (ambiguity). More signals -> more reason to spend the heavy tier.
        """
        anomalous = 0
        cascade = False
        for ev in diag.evidence:
            data = ev.data
            if not data:
                continue
            total = _as_float(data.get("total_requests", 0))
            errors = _as_float(data.get("error_requests", 0))
            error_rate = errors / total if total else 0.0
            latency = _as_float(data.get("avg_latency_s", 0.0))
            reachable = bool(data.get("reachable", True))
            if (
                not reachable
                or error_rate >= self._error_threshold
                or latency >= self._latency_threshold
            ):
                anomalous += 1
            if data.get("dependency_failures"):
                cascade = True

        score = anomalous
        if cascade:
            score += 1
        if len(diag.hypotheses) > 1:  # ambiguity: multiple candidate roots
            score += 1
        return score
