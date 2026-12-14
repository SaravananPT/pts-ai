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

import time
from typing import Any

import structlog

from opspilot_ai.a2a.client import A2ASpecialistClient, CallStats
from opspilot_ai.a2a.errors import A2AError, A2ATimeoutError
from opspilot_ai.a2a.specialists import (
    ROLE_DEPENDENCY,
    ROLE_TELEMETRY,
    SpecialistRequest,
    SpecialistResult,
)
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


def _trace_id(incident_id: str) -> str:
    """One correlation id per investigation: the API request id if one is bound
    (so API log lines, orchestrator spans and agent logs join), else the incident."""
    rid = structlog.contextvars.get_contextvars().get("request_id")
    return str(rid) if rid else f"inc-{incident_id}"


def _spans(
    role: str,
    trace_id: str,
    started: float,
    stats: CallStats,
    result: SpecialistResult | None,
    error: str | None,
) -> list[dict[str, Any]]:
    """Spans for one delegation. ``start`` is a perf_counter timestamp, used only
    to compute wall time across parallel delegations."""

    def span(name: str, dur: float, **extra: Any) -> dict[str, Any]:
        return {
            "trace_id": trace_id,
            "agent": role,
            "name": name,
            "start": started,
            "duration_s": round(dur, 6),
            **extra,
        }

    out = [
        span(
            "a2a.round_trip",
            stats.latency_s,
            retries=stats.retries,
            timeouts=stats.timeouts,
            error=error,
            cancel_sent=stats.cancel_sent,
        ),
        span("a2a.discovery", stats.discovery_s),
        span("a2a.client_setup", stats.setup_s),
        span("a2a.rpc", stats.rpc_s),
    ]
    if result is not None:
        out += [
            span("agent.execute", result.server_s),
            span(
                "agent.llm",
                result.inference_s,
                model=result.model,
                llm_attempts=result.llm_attempts,
                llm_failed=result.llm_failed,
            ),
            span("agent.rate_wait", result.rate_wait_s),
            span("a2a.transport", max(0.0, stats.last_rpc_s - result.server_s)),
        ]
    return out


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
            trace_id=_trace_id(incident.incident_id),
        )
        # Correlate incident_id ↔ LangGraph thread_id ↔ A2A context_id.
        context_id = f"a2a-{incident.incident_id}"
        started = time.perf_counter()
        try:
            result, stats = await client.send(req, context_id=context_id)
        except A2AError as exc:
            err_stats = exc.stats if isinstance(exc.stats, CallStats) else CallStats()
            return {
                "spans": _spans(role, req.trace_id, started, err_stats, None, type(exc).__name__),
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
            "spans": _spans(role, req.trace_id, started, stats, result, None),
        }
