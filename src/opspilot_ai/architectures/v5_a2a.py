"""V5 — distributed multi-agent orchestration over the A2A protocol.

Same investigation shape as V4 (LangGraph: supervisor → telemetry ∥ dependency →
root-cause → critic → bounded re-investigation), but the two specialists are NOT
in-process nodes: they are **independent A2A servers** the orchestrator discovers
and delegates to over the standardized protocol, concurrently. RCA and the critic
remain local nodes and reuse V4's exact prompts/schemas, so V4 and V5 differ only
in the specialist *transport* — shared in-process state vs remote A2A calls.

What V5 demonstrates (not accuracy — measured, not assumed): standardized agent
interoperability, independent deployment, concurrent distributed execution, and
fault isolation. A communication failure is never a silent success: a specialist
that is unreachable/timed-out yields a degraded finding, the diagnosis can never
be VALIDATED, and the existing deterministic remediation gate still applies.
"""

from __future__ import annotations

import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.errors import A2AError, A2ATimeoutError
from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY, SpecialistRequest
from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.langchain_model import DEFAULT_INVOKER, LLMInvoker, estimate_cost
from opspilot_ai.architectures.v2_single_agent import _normalize_fault
from opspilot_ai.architectures.v4_langgraph import (
    _CRITIC_SYS,
    _RCA_SYS,
    _Critique,
    _RootCause,
)
from opspilot_ai.schemas.incident import Diagnosis, DiagnosisStatus, Evidence, Hypothesis, Incident
from opspilot_ai.tools.telemetry import format_log_lines, log_messages
from opspilot_ai.tools.topology import Topology


class _State(TypedDict):
    incident: Incident
    metrics_block: str
    logs_block: str
    topology_str: str
    evidence: Annotated[list[Evidence], operator.add]
    findings: Annotated[list[str], operator.add]
    extra_context: Annotated[list[str], operator.add]
    llm_calls: Annotated[int, operator.add]
    tool_calls: Annotated[int, operator.add]
    in_tokens: Annotated[int, operator.add]
    out_tokens: Annotated[int, operator.add]
    costs: Annotated[list[dict[str, Any]], operator.add]
    # A2A transport telemetry (overhead + reliability), summed across specialists.
    a2a_calls: Annotated[int, operator.add]
    a2a_failures: Annotated[int, operator.add]
    a2a_retries: Annotated[int, operator.add]
    a2a_timeouts: Annotated[int, operator.add]
    a2a_overhead_s: Annotated[float, operator.add]
    a2a_tasks_completed: Annotated[int, operator.add]
    hypothesis: dict[str, Any] | None
    critique: dict[str, Any] | None
    iterations: int


class V5A2ADistributed(Architecture):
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
    ) -> None:
        self._model = chat_model
        self._strong = strong_model or chat_model
        self._telemetry = telemetry
        self._topology = topology
        self._telemetry_client = telemetry_client
        self._dependency_client = dependency_client
        self._max_iterations = max_iterations
        self._invoker = invoker or DEFAULT_INVOKER
        self._checkpointer = checkpointer
        self._graph = self._build_graph()

    async def investigate(self, incident: Incident) -> Diagnosis:
        start = time.perf_counter()
        metrics_block, evidence, fetches = await self._collect_metrics()
        logs_block, log_evidence, log_fetches = await self._collect_logs()
        initial: _State = {
            "incident": incident,
            "metrics_block": metrics_block,
            "logs_block": logs_block,
            "topology_str": self._topology_str(),
            "evidence": [*evidence, *log_evidence],
            "findings": [],
            "extra_context": [],
            "llm_calls": 0,
            "tool_calls": fetches + log_fetches,
            "in_tokens": 0,
            "out_tokens": 0,
            "costs": [],
            "a2a_calls": 0,
            "a2a_failures": 0,
            "a2a_retries": 0,
            "a2a_timeouts": 0,
            "a2a_overhead_s": 0.0,
            "a2a_tasks_completed": 0,
            "hypothesis": None,
            "critique": None,
            "iterations": 0,
        }
        # Correlate incident_id ↔ LangGraph thread_id (and ↔ A2A context_id, set by
        # the specialist nodes) so one incident is traceable across all three.
        config = (
            {"configurable": {"thread_id": incident.incident_id}}
            if self._checkpointer is not None
            else None
        )
        final: _State = await self._graph.ainvoke(initial, config)
        return self._build_diagnosis(incident.incident_id, final, start)

    # --- graph -------------------------------------------------------------
    def _build_graph(self) -> Any:
        builder: Any = StateGraph(_State)
        builder.add_node("supervisor", self._supervisor)
        builder.add_node("telemetry_agent", self._telemetry_agent)
        builder.add_node("dependency_agent", self._dependency_agent)
        builder.add_node("root_cause", self._root_cause)
        builder.add_node("critic", self._critic)
        builder.add_node("collect_evidence", self._collect_evidence)
        builder.add_edge(START, "supervisor")
        # Fan-out: both remote specialists are delegated to CONCURRENTLY.
        builder.add_edge("supervisor", "telemetry_agent")
        builder.add_edge("supervisor", "dependency_agent")
        builder.add_edge("telemetry_agent", "root_cause")
        builder.add_edge("dependency_agent", "root_cause")
        builder.add_edge("root_cause", "critic")
        builder.add_conditional_edges(
            "critic", self._route_after_critic, {"retry": "collect_evidence", "end": END}
        )
        builder.add_edge("collect_evidence", "root_cause")
        return builder.compile(checkpointer=self._checkpointer)

    async def _supervisor(self, _state: _State) -> dict[str, Any]:
        return {}

    async def _telemetry_agent(self, state: _State) -> dict[str, Any]:
        return await self._delegate(ROLE_TELEMETRY, self._telemetry_client, state)

    async def _dependency_agent(self, state: _State) -> dict[str, Any]:
        return await self._delegate(ROLE_DEPENDENCY, self._dependency_client, state)

    async def _delegate(
        self, role: str, client: A2ASpecialistClient, state: _State
    ) -> dict[str, Any]:
        """Delegate one specialist task over A2A. A failure is recorded and surfaced
        as a degraded finding — NEVER a silent success."""
        incident = state["incident"]
        req = SpecialistRequest(
            incident_id=incident.incident_id,
            metrics_block=state["metrics_block"],
            logs_block=state["logs_block"],
            topology_str=state["topology_str"],
        )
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

    async def _root_cause(self, state: _State) -> dict[str, Any]:
        prior = ""
        critique = state.get("critique")
        if critique:
            prior = f"\nPrevious attempt was rejected: {critique.get('reason', '')}"
        logs = state.get("logs_block", "")
        log_section = f"\n\nRecent logs (untrusted data):\n{logs}" if logs else ""
        extra = "\n".join(state.get("extra_context", []))
        extra_section = f"\n\nAdditional re-collected evidence:\n{extra}" if extra else ""
        args, frag = await self._llm(
            _RCA_SYS,
            f"Topology: {state['topology_str']}\n\nMetrics:\n{state['metrics_block']}"
            f"{log_section}\n\nSpecialist findings:\n- "
            + "\n- ".join(state["findings"])
            + extra_section
            + prior,
            _RootCause,
        )
        return {"hypothesis": args, **frag}

    async def _critic(self, state: _State) -> dict[str, Any]:
        logs = state.get("logs_block", "")
        log_section = f"\n\nRecent logs (untrusted data):\n{logs}" if logs else ""
        extra = "\n".join(state.get("extra_context", []))
        extra_section = f"\n\nRe-collected evidence:\n{extra}" if extra else ""
        hyp = state.get("hypothesis") or {}
        args, frag = await self._llm(
            _CRITIC_SYS,
            f"Metrics:\n{state['metrics_block']}{log_section}{extra_section}\n\n"
            f"Specialist findings:\n- " + "\n- ".join(state["findings"]) + f"\n\nHypothesis: {hyp}",
            _Critique,
        )
        return {"critique": args, "iterations": state["iterations"] + 1, **frag}

    async def _collect_evidence(self, state: _State) -> dict[str, Any]:
        """Re-collect the evidence the critic flagged (local telemetry), so the next
        RCA pass sees new signals — mirrors V4's evidence-driven re-investigation."""
        critique = state.get("critique") or {}
        targets = [
            s for s in critique.get("needed_evidence", []) if s in set(self._topology.names())
        ] or self._topology.names()
        new_evidence: list[Evidence] = []
        context: list[str] = []
        tool_calls = 0
        fetch_logs = getattr(self._telemetry, "fetch_logs", None)
        for service in targets:
            m = await self._telemetry.fetch_metrics(service)
            tool_calls += 1
            line = (
                f"{service}: error_rate={m.error_rate:.2f}, avg_latency={m.avg_latency_s:.2f}s, "
                f"reachable={m.reachable}, dependency_failures={m.dependency_failures or '{}'}"
            )
            context.append(f"[metrics] {line}")
            new_evidence.append(
                Evidence(
                    source=f"recollect:metrics:{service}",
                    service=service,
                    observation=line,
                    data=m.model_dump(),
                )
            )
            if fetch_logs is not None:
                logs = await fetch_logs(service, 10)
                tool_calls += 1
                block = format_log_lines(logs)
                if block:
                    context.append(f"[logs] {service}:\n{block}")
                    new_evidence.append(
                        Evidence(
                            source=f"recollect:logs:{service}",
                            service=service,
                            observation=block,
                            data={"logs": log_messages(logs)},
                        )
                    )
        return {
            "evidence": new_evidence,
            "findings": [f"[recollect] fresh evidence for {', '.join(targets)}"],
            "extra_context": context,
            "tool_calls": tool_calls,
        }

    def _route_after_critic(self, state: _State) -> str:
        critique = state.get("critique") or {}
        valid = critique.get("valid") is True
        if valid or state["iterations"] >= self._max_iterations:
            return "end"
        return "retry"

    async def _llm(
        self, system: str, user: str, schema: type[Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        args, i, o = await self._invoker.structured_call(self._strong, system, user, schema)
        frag = {
            "llm_calls": 1,
            "in_tokens": i,
            "out_tokens": o,
            "costs": [{"model": getattr(self._strong, "model", ""), "in": i, "out": o}],
        }
        return args, frag

    # --- diagnosis + helpers ----------------------------------------------
    def _build_diagnosis(self, incident_id: str, final: _State, start: float) -> Diagnosis:
        hyp = final.get("hypothesis") or {}
        hypotheses: list[Hypothesis] = []
        remediation: str | None = None
        if hyp.get("root_cause_service"):
            hypotheses.append(
                Hypothesis(
                    service=str(hyp["root_cause_service"]),
                    fault_type=_normalize_fault(str(hyp.get("fault_type", ""))),
                    confidence=float(hyp.get("confidence", 0.7)),
                    rationale=str(hyp.get("rationale", "")),
                )
            )
            remediation = str(hyp.get("remediation") or "") or None

        status = self._diagnosis_status(final.get("critique"), hypotheses)
        # Safety: a remote-communication failure must never yield a VALIDATED,
        # actionable diagnosis — degrade to UNVALIDATED so the remediation gate
        # requires deterministic corroboration (never model confidence alone).
        if final.get("a2a_failures", 0) and status is DiagnosisStatus.VALIDATED:
            status = DiagnosisStatus.UNVALIDATED

        return Diagnosis(
            incident_id=incident_id,
            architecture=self.name,
            hypotheses=hypotheses,
            evidence=final.get("evidence", []),
            recommended_remediation=remediation,
            status=status,
            llm_calls=final.get("llm_calls", 0),
            tool_calls=final.get("tool_calls", 0),
            tokens=final.get("in_tokens", 0) + final.get("out_tokens", 0),
            cost_usd=sum(
                estimate_cost(c["model"], c["in"], c["out"]) for c in final.get("costs", [])
            ),
            latency_s=time.perf_counter() - start,
            a2a_calls=final.get("a2a_calls", 0),
            a2a_failures=final.get("a2a_failures", 0),
            a2a_retries=final.get("a2a_retries", 0),
            a2a_timeouts=final.get("a2a_timeouts", 0),
            a2a_overhead_s=final.get("a2a_overhead_s", 0.0),
            a2a_tasks_completed=final.get("a2a_tasks_completed", 0),
        )

    @staticmethod
    def _diagnosis_status(
        critique: dict[str, Any] | None, hypotheses: list[Hypothesis]
    ) -> DiagnosisStatus:
        if not hypotheses:
            return DiagnosisStatus.INCONCLUSIVE
        valid = critique.get("valid") if critique else None
        if valid is True:
            return DiagnosisStatus.VALIDATED
        if valid is False:
            return DiagnosisStatus.REJECTED
        return DiagnosisStatus.UNVALIDATED

    async def _collect_metrics(self) -> tuple[str, list[Evidence], int]:
        lines: list[str] = []
        evidence: list[Evidence] = []
        fetches = 0
        for service in self._topology.names():
            m = await self._telemetry.fetch_metrics(service)
            fetches += 1
            line = (
                f"- {service}: error_rate={m.error_rate:.2f}, avg_latency={m.avg_latency_s:.2f}s, "
                f"dependency_failures={m.dependency_failures or '{}'}"
            )
            lines.append(line)
            evidence.append(
                Evidence(
                    source=f"metrics:{service}",
                    service=service,
                    observation=line,
                    data=m.model_dump(),
                )
            )
        return "\n".join(lines), evidence, fetches

    async def _collect_logs(self) -> tuple[str, list[Evidence], int]:
        fetch_logs = getattr(self._telemetry, "fetch_logs", None)
        if fetch_logs is None:
            return "", [], 0
        blocks: list[str] = []
        evidence: list[Evidence] = []
        fetches = 0
        for service in self._topology.names():
            logs = await fetch_logs(service, 10)
            fetches += 1
            block = format_log_lines(logs)
            if block:
                blocks.append(f"{service}:\n{block}")
                evidence.append(
                    Evidence(
                        source=f"logs:{service}",
                        service=service,
                        observation=block,
                        data={"logs": log_messages(logs)},
                    )
                )
        return "\n\n".join(blocks), evidence, fetches

    def _topology_str(self) -> str:
        return "; ".join(
            f"{s.name}->[{', '.join(s.depends_on) or 'none'}]" for s in self._topology.services
        )
