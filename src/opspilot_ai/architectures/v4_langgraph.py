"""V4 — stateful, parallel multi-agent orchestration with LangGraph.

A ``StateGraph`` wires specialists into a graph rather than a line:

    supervisor ──▶ telemetry_agent ─┐
               └─▶ dependency_agent ─┴─▶ root_cause ──▶ critic ──▶ END
                                                    ▲            │
                                                    └────────────┘  (re-investigate
                                                        if the critique rejects it,
                                                        bounded by max_iterations)

What this architecture demonstrates that V1-V3 cannot:
- **Parallel execution:** telemetry_agent and dependency_agent run concurrently
  (fan-out), their evidence merged via reducers (fan-in).
- **Shared state** across agents (``operator.add`` reducers).
- **Reflection / self-correction:** a critic validates the hypothesis and can
  send the graph back for another pass — a bounded loop, not an open one.

Phase 15: the graph itself lives in :mod:`investigation_core` (shared with V5 so
the two differ only in specialist transport). This class supplies the in-process
specialists. ``profile="historical"`` (registry id ``v4``) is byte-identical to the
benchmarked V4; ``profile="evidence"`` (``v4e``) is the evidence-gated contract.
"""

from __future__ import annotations

from typing import Any

from opspilot_ai.architectures.base import TelemetrySource
from opspilot_ai.architectures.investigation_core import (
    _CRITIC_SYS,
    _DEPENDENCY_SYS,
    _RCA_SYS,
    _TELEMETRY_SYS,
    PROFILE_EVIDENCE,
    PROFILE_HISTORICAL,
    InvestigationGraph,
    InvestigationState,
    _Critique,
    _DependencyFindings,
    _RootCause,
    _TelemetryFindings,
)
from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.tools.topology import Topology

# Re-exported for backward compatibility (A2A specialists and tests import these).
_State = InvestigationState
__all__ = [
    "PROFILE_EVIDENCE",
    "PROFILE_HISTORICAL",
    "_CRITIC_SYS",
    "_DEPENDENCY_SYS",
    "_RCA_SYS",
    "_TELEMETRY_SYS",
    "V4LangGraph",
    "_Critique",
    "_DependencyFindings",
    "_RootCause",
    "_State",
    "_TelemetryFindings",
]


class V4LangGraph(InvestigationGraph):
    name = "v4_langgraph"

    def __init__(
        self,
        chat_model: Any,
        telemetry: TelemetrySource,
        topology: Topology,
        *,
        max_iterations: int = 2,
        fast_model: Any | None = None,
        strong_model: Any | None = None,
        checkpointer: Any | None = None,
        invoker: LLMInvoker | None = None,
        profile: str = PROFILE_HISTORICAL,
    ) -> None:
        # Cost-aware routing: cheap model for the specialist summaries, strong
        # model for the hard correlation (root cause) and critique.
        self._fast = fast_model or chat_model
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
            self.name = "v4e_evidence_gated"

    async def _telemetry_agent(self, state: InvestigationState) -> dict[str, Any]:
        p = self.profile
        args, frag = await self._llm(
            self._fast,
            p.telemetry_sys,
            p.telemetry_user(
                state["metrics_block"], state.get("logs_block", ""), state["assessment_block"]
            ),
            _TelemetryFindings,
        )
        return {"findings": [p.telemetry_finding(args)], **frag}

    async def _dependency_agent(self, state: InvestigationState) -> dict[str, Any]:
        p = self.profile
        args, frag = await self._llm(
            self._fast,
            p.dependency_sys,
            p.dependency_user(
                state["topology_str"], state["metrics_block"], state["assessment_block"]
            ),
            _DependencyFindings,
        )
        return {"findings": [p.dependency_finding(args)], **frag}
