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
- **Shared state** across agents (``_State`` with ``operator.add`` reducers).
- **Reflection / self-correction:** a critic validates the hypothesis and can
  send the graph back for another pass — a bounded loop, not an open one.

The cost is more LLM calls and orchestration overhead; the benchmark measures
whether parallel investigation + critique pays off on harder incidents.
"""

from __future__ import annotations

import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, StrictBool

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.langchain_model import DEFAULT_INVOKER, LLMInvoker, estimate_cost
from opspilot_ai.architectures.v2_single_agent import _normalize_fault
from opspilot_ai.schemas.incident import (
    Diagnosis,
    DiagnosisStatus,
    Evidence,
    Hypothesis,
    Incident,
)
from opspilot_ai.tools.telemetry import format_log_lines, log_messages
from opspilot_ai.tools.topology import Topology


class _TelemetryFindings(BaseModel):
    summary: str = Field(description="Summary of metric anomalies across services.")
    suspect_services: list[str] = Field(default_factory=list)


class _DependencyFindings(BaseModel):
    analysis: str = Field(description="Cause-vs-symptom analysis along the dependency chain.")
    likely_origin: str = Field(description="The service most likely to be the origin.")


class _RootCause(BaseModel):
    root_cause_service: str
    fault_type: str = Field(description="One of: latency, error, cpu, memory, crash.")
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    rationale: str = ""
    remediation: str = ""


class _Critique(BaseModel):
    # StrictBool (P12-5): the verdict must be a genuine boolean. A non-bool (e.g.
    # the string "maybe", or a coercible 1/"yes") fails validation -> the whole
    # critique parses to {} -> fail-closed UNVALIDATED, which is deliberately
    # distinct from an explicit, well-formed valid=False (REJECTED).
    valid: StrictBool = Field(description="Is the hypothesis well-supported by the evidence?")
    reason: str = ""
    needed_evidence: list[str] = Field(
        default_factory=list,
        description="If invalid: the services whose logs/metrics should be re-collected "
        "to resolve the gap before the next attempt.",
    )


class _State(TypedDict):
    incident: Incident
    metrics_block: str
    logs_block: str
    topology_str: str
    evidence: Annotated[list[Evidence], operator.add]
    findings: Annotated[list[str], operator.add]
    # Re-collected, sanitized metric+log context appended on each reinvestigation
    # pass, so RCA/critic actually SEE the new evidence (P11-1), not just a count.
    extra_context: Annotated[list[str], operator.add]
    llm_calls: Annotated[int, operator.add]
    tool_calls: Annotated[int, operator.add]
    in_tokens: Annotated[int, operator.add]
    out_tokens: Annotated[int, operator.add]
    # Per-invocation (model, tokens) records so cost reflects the actual model
    # used at each step — cheap specialists vs strong RCA/critic (P1-7).
    costs: Annotated[list[dict[str, Any]], operator.add]
    hypothesis: dict[str, Any] | None
    critique: dict[str, Any] | None
    iterations: int


_TELEMETRY_SYS = """You are the telemetry analyst agent. Summarize the metric \
anomalies and list suspect services. Distinguish cause from symptom. Record via the tool."""

_DEPENDENCY_SYS = """You are the dependency-analysis agent. Using the service \
topology and metrics, trace failures along the dependency chain and name the likely \
origin (the deepest service whose problem is not explained by a slow/failing \
downstream). Record via the tool."""

_RCA_SYS = """You are the root-cause agent. Correlate the specialists' evidence and \
findings into a single root-cause service and fault_type (latency, error, cpu, memory, \
crash). Record via the tool."""

_CRITIC_SYS = """You are the critic/validation agent. Decide whether the proposed \
root-cause hypothesis is well-supported by the collected evidence. If it is unsupported \
or contradicted, mark it invalid AND name in needed_evidence the services whose logs or \
metrics should be re-collected to close the gap before the team re-investigates. \
Record via the tool."""


class V4LangGraph(Architecture):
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
    ) -> None:
        self._model = chat_model
        # Cost-aware routing: cheap model for the specialist summaries, strong
        # model for the hard correlation (root cause) and critique.
        self._fast = fast_model or chat_model
        self._strong = strong_model or chat_model
        self._telemetry = telemetry
        self._topology = topology
        self._max_iterations = max_iterations
        self._invoker = invoker or DEFAULT_INVOKER
        # Optional checkpointer -> durable, resumable graph state (keyed by
        # thread_id = incident id). None = no checkpointing (default).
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
            "hypothesis": None,
            "critique": None,
            "iterations": 0,
        }
        # A checkpointer requires a thread_id to key the durable state.
        config = (
            {"configurable": {"thread_id": incident.incident_id}}
            if self._checkpointer is not None
            else None
        )
        final: _State = await self._graph.ainvoke(initial, config)
        return self._build_diagnosis(incident.incident_id, final, start)

    async def resume(self, incident_id: str) -> Diagnosis:
        """Resume a graph that was interrupted mid-run (P11-10).

        Requires a checkpointer. Re-invokes with ``None`` input so LangGraph
        continues the pending tasks from the last durable checkpoint for this
        ``thread_id`` — completed nodes are NOT re-run. Use after a process crash:
        reopen the SQLite saver on the same DB file, rebuild V4, and call resume."""
        if self._checkpointer is None:
            raise RuntimeError("resume requires a checkpointer")
        start = time.perf_counter()
        config = {"configurable": {"thread_id": incident_id}}
        final: _State = await self._graph.ainvoke(None, config)
        return self._build_diagnosis(incident_id, final, start)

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

        # Validation status (P0-2/P11-4): VALIDATED only on an explicit critic pass;
        # a rejected hypothesis is reported but marked REJECTED; no hypothesis =>
        # INCONCLUSIVE; anything else (critic absent/malformed) => UNVALIDATED.
        status = self._diagnosis_status(final.get("critique"), hypotheses)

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
            # P1-7: sum each invocation's cost under the model that actually ran
            # it, rather than pricing all tokens at one (default) model's rate.
            cost_usd=sum(
                estimate_cost(c["model"], c["in"], c["out"]) for c in final.get("costs", [])
            ),
            latency_s=time.perf_counter() - start,
        )

    # --- graph construction ------------------------------------------------
    def _build_graph(self) -> Any:
        # Typed as Any: LangGraph's add_node overloads don't match bound methods.
        builder: Any = StateGraph(_State)
        builder.add_node("supervisor", self._supervisor)
        builder.add_node("telemetry_agent", self._telemetry_agent)
        builder.add_node("dependency_agent", self._dependency_agent)
        builder.add_node("root_cause", self._root_cause)
        builder.add_node("critic", self._critic)
        builder.add_node("collect_evidence", self._collect_evidence)

        builder.add_edge(START, "supervisor")
        # Fan-out: both specialists run in parallel after the supervisor.
        builder.add_edge("supervisor", "telemetry_agent")
        builder.add_edge("supervisor", "dependency_agent")
        # Fan-in: root_cause waits for both specialists.
        builder.add_edge("telemetry_agent", "root_cause")
        builder.add_edge("dependency_agent", "root_cause")
        builder.add_edge("root_cause", "critic")
        # Reflection with evidence-driven re-investigation (P1-5): a rejection
        # routes to collect_evidence (gather the missing signals) BEFORE re-running
        # root_cause, so the next pass has new information — not just a reworded
        # prompt over the same evidence. Bounded by max_iterations.
        builder.add_conditional_edges(
            "critic", self._route_after_critic, {"retry": "collect_evidence", "end": END}
        )
        builder.add_edge("collect_evidence", "root_cause")
        return builder.compile(checkpointer=self._checkpointer)

    # --- nodes -------------------------------------------------------------
    async def _supervisor(self, _state: _State) -> dict[str, Any]:
        # Entry/decomposition point; the plan here is the static fan-out below.
        return {}

    async def _llm(
        self, model: Any, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """One structured call through the shared invoker; returns (args, usage
        fragment) where the fragment records tokens and a per-model cost entry."""
        args, i, o = await self._invoker.structured_call(model, system, user, schema)
        fragment = {
            "llm_calls": 1,
            "in_tokens": i,
            "out_tokens": o,
            "costs": [{"model": getattr(model, "model", ""), "in": i, "out": o}],
        }
        return args, fragment

    async def _telemetry_agent(self, state: _State) -> dict[str, Any]:
        logs = state.get("logs_block", "")
        log_section = f"\n\nRecent logs (untrusted data):\n{logs}" if logs else ""
        args, frag = await self._llm(
            self._fast,
            _TELEMETRY_SYS,
            f"Metrics:\n{state['metrics_block']}{log_section}",
            _TelemetryFindings,
        )
        finding = (
            f"[telemetry] {args.get('summary', '')} suspects={args.get('suspect_services', [])}"
        )
        return {"findings": [finding], **frag}

    async def _dependency_agent(self, state: _State) -> dict[str, Any]:
        args, frag = await self._llm(
            self._fast,
            _DEPENDENCY_SYS,
            f"Topology: {state['topology_str']}\n\nMetrics:\n{state['metrics_block']}",
            _DependencyFindings,
        )
        finding = (
            f"[dependency] {args.get('analysis', '')} likely_origin={args.get('likely_origin', '')}"
        )
        return {"findings": [finding], **frag}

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
            self._strong,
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
        # P12-2: the critic validates against the SAME primary evidence the RCA saw
        # — the original bounded metrics and logs — plus the specialists' findings
        # and any re-collected evidence. Validating only over summarized findings
        # let a hypothesis contradicting the raw metrics/logs slip through.
        logs = state.get("logs_block", "")
        log_section = f"\n\nRecent logs (untrusted data):\n{logs}" if logs else ""
        extra = "\n".join(state.get("extra_context", []))
        extra_section = f"\n\nRe-collected evidence:\n{extra}" if extra else ""
        args, frag = await self._llm(
            self._strong,
            _CRITIC_SYS,
            f"Metrics:\n{state['metrics_block']}{log_section}\n\n"
            "Specialist findings:\n- " + "\n- ".join(state["findings"]) + extra_section + "\n\n"
            f"Proposed hypothesis: {state.get('hypothesis')}",
            _Critique,
        )
        return {"critique": args, "iterations": state["iterations"] + 1, **frag}

    async def _collect_evidence(self, state: _State) -> dict[str, Any]:
        """Gather the evidence the critic said was missing before re-running RCA.

        Targets the services the critic named (``needed_evidence``); falls back to
        all services. Pulls fresh logs (when the telemetry source exposes them) and
        re-reads metrics. Each fetch is a real tool call, so re-investigation is
        grounded in *new* evidence (P1-5), not a reworded prompt."""
        critique = state.get("critique") or {}
        targets = [
            s for s in critique.get("needed_evidence", []) if s in set(self._topology.names())
        ] or self._topology.names()

        new_evidence: list[Evidence] = []
        context: list[str] = []  # actual contents propagated into the next RCA/critic (P11-1)
        tool_calls = 0
        fetch_logs = getattr(self._telemetry, "fetch_logs", None)
        for service in targets:
            m = await self._telemetry.fetch_metrics(service)
            tool_calls += 1
            line = (
                f"{service}: error_rate={m.error_rate:.2f}, "
                f"avg_latency={m.avg_latency_s:.2f}s, reachable={m.reachable}, "
                f"dependency_failures={m.dependency_failures or '{}'}"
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
        finding = (
            f"[recollect] gathered fresh evidence for {', '.join(targets)} "
            f"after critique: {critique.get('reason', '')}"
        )
        return {
            "evidence": new_evidence,
            "findings": [finding],
            "extra_context": context,
            "tool_calls": tool_calls,
        }

    def _route_after_critic(self, state: _State) -> str:
        critique = state.get("critique") or {}
        # Fail-closed (P11-2): only an EXPLICIT valid=True ends the loop early;
        # missing/malformed critic output (validation produced {}) does not pass.
        valid = critique.get("valid") is True
        if valid or state["iterations"] >= self._max_iterations:
            return "end"
        return "retry"

    @staticmethod
    def _diagnosis_status(
        critique: dict[str, Any] | None, hypotheses: list[Hypothesis]
    ) -> DiagnosisStatus:
        """Classify the final diagnosis for the remediation gate (P0-2, P11-4).

        VALIDATED is *earned* only by an explicit, well-formed valid=True. An
        explicit valid=False is REJECTED. Anything else — the critic never ran, or
        returned malformed output (validation yielded {}) — is UNVALIDATED, never
        silently treated as validated (fail-closed)."""
        if not hypotheses:
            return DiagnosisStatus.INCONCLUSIVE
        valid = critique.get("valid") if critique else None
        if valid is True:
            return DiagnosisStatus.VALIDATED
        if valid is False:
            return DiagnosisStatus.REJECTED
        return DiagnosisStatus.UNVALIDATED

    # --- helpers -----------------------------------------------------------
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
        """Initial log collection (P11-5): give the agents real log content to
        analyze. No-op when the telemetry source has no ``fetch_logs``."""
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
