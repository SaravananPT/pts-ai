"""V1+ — a stronger DETERMINISTIC baseline: metric graph-walk plus log rules.

The plain V1 reads only metrics, so it cannot tell an OOM from generic
latency/crash. This baseline keeps V1's dependency-walk localization but then
classifies the fault at the root service using **known log signatures**
(``tools.signatures``) — no LLM. Its purpose (P11-8) is to answer, honestly,
whether the LLM architectures add value *beyond* a strong rule engine that
already knows the common DevOps error strings. If an LLM cannot beat this, its
cost is not justified.
"""

from __future__ import annotations

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Incident
from opspilot_ai.tools.signatures import classify_logs
from opspilot_ai.tools.telemetry import format_log_lines, log_messages
from opspilot_ai.tools.topology import Topology


class V1PlusLogRules(Architecture):
    name = "v1_log_rules"

    def __init__(self, telemetry: TelemetrySource, topology: Topology) -> None:
        self._telemetry = telemetry
        self._topology = topology
        self._v1 = V1Deterministic(telemetry, topology)

    async def investigate(self, incident: Incident) -> Diagnosis:
        diag = await self._v1.investigate(incident)
        diag.architecture = self.name
        top = diag.top_hypothesis
        fetch_logs = getattr(self._telemetry, "fetch_logs", None)
        if top is None or fetch_logs is None:
            return diag

        logs = await fetch_logs(top.service, 20)
        diag.tool_calls += 1
        messages = log_messages(logs)
        fault = classify_logs(messages)
        if fault is not None:
            diag.evidence.append(
                Evidence(
                    source=f"logs:{top.service}",
                    service=top.service,
                    observation=format_log_lines(logs),
                    data={"logs": messages},
                )
            )
            if fault != top.fault_type:
                # Log signature is more specific than the metric-only guess (e.g.
                # OOM/cpu), so it refines the fault classification.
                top.rationale += (
                    f" [log-rule] reclassified {top.fault_type} -> {fault} from log signature."
                )
                top.fault_type = fault
        return diag
