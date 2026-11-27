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
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Incident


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

        confident = (
            top is not None and top.fault_type != "unknown" and top.confidence >= self._threshold
        )
        if confident:
            assert top is not None
            cheap.architecture = f"router->{self._cheap.name}"
            cheap.evidence.append(
                Evidence(
                    source="router",
                    observation=(
                        f"handled by {self._cheap.name}: confidence "
                        f"{top.confidence:.2f} >= {self._threshold}"
                    ),
                )
            )
            return cheap

        escalated = await self._escalate.investigate(incident)
        escalated.architecture = f"router->{self._escalate.name}"
        # Fold in the cheap probe's real cost — the router paid for both.
        escalated.latency_s += cheap.latency_s
        escalated.tool_calls += cheap.tool_calls
        escalated.llm_calls += cheap.llm_calls
        escalated.tokens += cheap.tokens
        escalated.cost_usd += cheap.cost_usd
        prior = f"{top.confidence:.2f}" if top else "none"
        escalated.evidence.append(
            Evidence(
                source="router",
                observation=(
                    f"escalated {self._cheap.name} (confidence {prior} < {self._threshold}) "
                    f"-> {self._escalate.name}"
                ),
            )
        )
        return escalated
