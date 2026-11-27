"""V3 — sequential multi-agent pipeline.

Specialist agents run in a fixed order, each with a narrow job, handing structured
state forward:

  1. (deterministic) collect metrics evidence for every service;
  2. **Telemetry analyst** (LLM): summarize the evidence, flag suspect services;
  3. **Root-cause analyst** (LLM): correlate evidence + suspicions -> diagnosis.

Unlike V2 (one autonomous agent looping over tools), V3 is a deterministic
pipeline of specialists. It trades V2's flexibility for a predictable, auditable
sequence — useful when the investigation steps are well understood.
"""

from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.langchain_model import estimate_cost
from opspilot_ai.architectures.v2_single_agent import _normalize_fault
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.tools.topology import Topology


class _Findings(BaseModel):
    summary: str = Field(description="Concise summary of the anomalies observed.")
    suspect_services: list[str] = Field(default_factory=list, description="Services to suspect.")


class _RootCause(BaseModel):
    root_cause_service: str = Field(description="The single root-cause service.")
    fault_type: str = Field(description="One of: latency, error, cpu, memory, crash.")
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    rationale: str = Field(description="Evidence-based reasoning.")
    remediation: str = Field(default="")


_ANALYST_SYS = """\
You are a telemetry analyst. Given per-service metrics, summarize the anomalies
and list the services most worth suspecting. Reason about cause vs. symptom:
a service that is slow/erroring only because it waits on a slow/failing downstream
is a symptom, not the cause. Record your findings via the tool."""

_RCA_SYS = """\
You are a root-cause analyst. Given per-service metrics and a colleague's findings,
identify the single ROOT-CAUSE service and fault_type (latency, error, cpu, memory,
crash). The root cause is the deepest service whose problem is not explained by one
of its own downstream dependencies. Note: uniform latency across a chain with no
errors points to the deepest service that has no slow downstream. Record via the tool."""


class V3Sequential(Architecture):
    name = "v3_sequential"

    def __init__(self, chat_model: Any, telemetry: TelemetrySource, topology: Topology) -> None:
        self._model = chat_model
        self._telemetry = telemetry
        self._topology = topology

    async def investigate(self, incident: Incident) -> Diagnosis:
        start = time.perf_counter()

        # Step 1 (deterministic): gather evidence.
        evidence_block, evidence, tool_calls = await self._collect_evidence()
        topo = self._topology_str()

        in_tok = out_tok = 0

        # Step 2 (LLM): telemetry analyst.
        findings, i1, o1 = await self._structured_call(
            _ANALYST_SYS,
            f"Service topology (caller -> deps): {topo}\n\nMetrics:\n{evidence_block}",
            _Findings,
        )
        in_tok += i1
        out_tok += o1

        # Step 3 (LLM): root-cause analyst.
        rca, i2, o2 = await self._structured_call(
            _RCA_SYS,
            f"Service topology: {topo}\n\nMetrics:\n{evidence_block}\n\n"
            f"Analyst findings: {findings}",
            _RootCause,
        )
        in_tok += i2
        out_tok += o2

        hypotheses: list[Hypothesis] = []
        remediation: str | None = None
        if rca.get("root_cause_service"):
            hypotheses.append(
                Hypothesis(
                    service=str(rca["root_cause_service"]),
                    fault_type=_normalize_fault(str(rca.get("fault_type", ""))),
                    confidence=float(rca.get("confidence", 0.7)),
                    rationale=str(rca.get("rationale", "")),
                )
            )
            remediation = str(rca.get("remediation") or "") or None

        return Diagnosis(
            incident_id=incident.incident_id,
            architecture=self.name,
            hypotheses=hypotheses,
            evidence=evidence,
            recommended_remediation=remediation,
            llm_calls=2,
            tool_calls=tool_calls,
            tokens=in_tok + out_tok,
            cost_usd=estimate_cost(getattr(self._model, "model", ""), in_tok, out_tok),
            latency_s=time.perf_counter() - start,
        )

    async def _collect_evidence(self) -> tuple[str, list[Evidence], int]:
        lines: list[str] = []
        evidence: list[Evidence] = []
        calls = 0
        for service in self._topology.names():
            m = await self._telemetry.fetch_metrics(service)
            calls += 1
            lines.append(
                f"- {service}: error_rate={m.error_rate:.2f}, avg_latency={m.avg_latency_s:.2f}s, "
                f"dependency_failures={m.dependency_failures or '{}'}"
            )
            evidence.append(
                Evidence(source=f"metrics:{service}", observation=lines[-1], data=m.model_dump())
            )
        return "\n".join(lines), evidence, calls

    def _topology_str(self) -> str:
        return "; ".join(
            f"{s.name}->[{', '.join(s.depends_on) or 'none'}]" for s in self._topology.services
        )

    async def _structured_call(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any], int, int]:
        async def _record(**_: Any) -> str:
            return "ok"

        tool = StructuredTool.from_function(
            coroutine=_record,
            name="record",
            description="Record the structured result for this step.",
            args_schema=schema,
        )
        bound = self._model.bind_tools([tool])
        ai = await bound.ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
        usage: Any = ai.usage_metadata or {}
        args: dict[str, Any] = ai.tool_calls[0]["args"] if ai.tool_calls else {}
        return args, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
