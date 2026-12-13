"""V5 — distributed multi-agent orchestration over the A2A protocol.

Same investigation as V4 — literally the same code since Phase 15
(:class:`~opspilot_ai.architectures.investigation_core.InvestigationGraph`) —
but the two specialists are NOT in-process nodes: they are **independent A2A
servers** the orchestrator discovers and delegates to over the standardized
protocol, concurrently. RCA and the critic stay local. V4 and V5 therefore differ
only in specialist *transport*; a test asserts the prompts are byte-identical.

What V5 demonstrates (not accuracy — measured, not assumed): standardized agent
interoperability, independent deployment, concurrent distributed execution, and
fault isolation. A communication failure is never a silent success: an
unreachable/timed-out specialist yields a degraded finding, the diagnosis can
never be VALIDATED, and the deterministic remediation gate still applies.
"""

from __future__ import annotations

from typing import Any

from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.errors import A2AError, A2ATimeoutError
from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY, SpecialistRequest
from opspilot_ai.architectures.base import TelemetrySource
from opspilot_ai.architectures.investigation_core import (
    PROFILE_EVIDENCE,
    PROFILE_HISTORICAL,
    InvestigationGraph,
    InvestigationState,
)
from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.tools.topology import Topology

# Backward-compatible alias.
_State = InvestigationState


class V5A2ADistributed(InvestigationGraph):
    name = "v5_a2a"

    def __init__(
        self,
        chat_model: Any,
        telemetry: TelemetrySource,
        topology: Topology,
        *,
        telemetry_client: A2ASpecialistClient,
        dependency_client: A2ASpecialistClient,
        max_iterations: int = 2,
        strong_model: Any | None = None,
        checkpointer: Any | None = None,
        invoker: LLMInvoker | None = None,
        profile: str = PROFILE_HISTORICAL,
    ) -> None:
        self._telemetry_client = telemetry_client
        self._dependency_client = dependency_client
        super().__init__(
            chat_model,
            telemetry,
            topology,
            max_iterations=max_iterations,
            strong_model=strong_model,
            checkpointer=checkpointer,
            invoker=invoker,
            profile=profile,
        )
        if profile == PROFILE_EVIDENCE:
            self.name = "v5e_evidence_gated"

    async def _telemetry_agent(self, state: InvestigationState) -> dict[str, Any]:
        return await self._delegate(ROLE_TELEMETRY, self._telemetry_client, state)

    async def _dependency_agent(self, state: InvestigationState) -> dict[str, Any]:
        return await self._delegate(ROLE_DEPENDENCY, self._dependency_client, state)

    async def _delegate(
        self, role: str, client: A2ASpecialistClient, state: InvestigationState
    ) -> dict[str, Any]:
        """Delegate one specialist task over A2A. A failure is recorded and surfaced
        as a degraded finding — NEVER a silent success."""
        incident = state["incident"]
        req = SpecialistRequest(
            incident_id=incident.incident_id,
            metrics_block=state["metrics_block"],
            logs_block=state["logs_block"],
            topology_str=state["topology_str"],
            profile=self.profile.name,
            assessment_block=state.get("assessment_block", ""),
        )
        # Correlate incident_id ↔ LangGraph thread_id ↔ A2A context_id.
        context_id = f"a2a-{incident.incident_id}"
        try:
            result, stats = await client.send(req, context_id=context_id)
        except A2AError as exc:
            return {
                "findings": [
                    f"[{role}] UNAVAILABLE ({type(exc).__name__}): remote specialist did not "
                    f"return findings; proceeding with reduced evidence."
                ],
                "a2a_calls": 1,
                "a2a_failures": 1,
                "a2a_timeouts": 1 if isinstance(exc, A2ATimeoutError) else 0,
            }
        return {
            "findings": [result.finding],
            "llm_calls": 1,
            "in_tokens": result.in_tokens,
            "out_tokens": result.out_tokens,
            "costs": [{"model": result.model, "in": result.in_tokens, "out": result.out_tokens}],
            "a2a_calls": 1,
            "a2a_tasks_completed": 1,
            "a2a_retries": stats.retries,
            "a2a_timeouts": stats.timeouts,
            "a2a_overhead_s": stats.latency_s,
        }
