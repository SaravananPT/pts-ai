"""V1 — deterministic Python incident handling (no LLM).

The baseline to beat. It gathers metrics from every service, then walks the
dependency graph from the entry point, following failing downstream calls until
it reaches a service whose failure is *not* explained by a downstream
dependency. That service is the root cause; its own signals (latency vs errors)
classify the fault type.

This is fast, free, and deterministic — but it only handles failures that fit
its hand-coded heuristics. Later architectures must justify their cost by
beating it on incidents it cannot reason about.
"""

from __future__ import annotations

import time

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.schemas.incident import Diagnosis, Evidence, Hypothesis, Incident
from opspilot_ai.tools.signatures import cpu_saturated, starved_caller
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import Topology

_REMEDIATION = {
    "latency": "Investigate {svc} latency (slow downstream provider or resource "
    "saturation); consider scaling or restarting {svc}.",
    "cpu": "{svc} is slow and using a full CPU core or more; look for a hot loop or a traffic "
    "spike, then scale or restart {svc}.",
    "error": "Roll back the most recent {svc} change and/or restart {svc}; inspect its error logs.",
    "crash": "Restart {svc} and review crash logs / resource limits.",
    "unknown": "Escalate: {svc} shows anomalies that do not match a known pattern.",
}


class V1Deterministic(Architecture):
    name = "v1_deterministic"

    def __init__(
        self,
        telemetry: TelemetrySource,
        topology: Topology,
        *,
        error_rate_threshold: float = 0.2,
        latency_threshold_s: float = 1.0,
    ) -> None:
        self._telemetry = telemetry
        self._topology = topology
        self._error_threshold = error_rate_threshold
        self._latency_threshold = latency_threshold_s

    async def investigate(self, incident: Incident) -> Diagnosis:
        start = time.perf_counter()
        metrics: dict[str, ServiceMetrics] = {}
        evidence: list[Evidence] = []
        tool_calls = 0

        for service in self._topology.names():
            m = await self._telemetry.fetch_metrics(service)
            tool_calls += 1
            metrics[service] = m
            evidence.append(
                Evidence(
                    source=f"metrics:{service}",
                    service=service,
                    observation=(
                        f"{service}: error_rate={m.error_rate:.2f}, "
                        f"avg_latency={m.avg_latency_s:.2f}s, "
                        f"dep_failures={m.dependency_failures or '{}'}"
                    ),
                    data=m.model_dump(),
                )
            )

        hypotheses = self._rank_hypotheses(metrics)
        remediation = None
        if hypotheses:
            top = hypotheses[0]
            remediation = _REMEDIATION[top.fault_type].format(svc=top.service)

        return Diagnosis(
            incident_id=incident.incident_id,
            architecture=self.name,
            hypotheses=hypotheses,
            evidence=evidence,
            recommended_remediation=remediation,
            tool_calls=tool_calls,
            latency_s=time.perf_counter() - start,
        )

    def _rank_hypotheses(self, metrics: dict[str, ServiceMetrics]) -> list[Hypothesis]:
        roots: list[Hypothesis] = []
        for entry in self._topology.entry_services():
            root = self._walk_to_root(entry, metrics)
            if root is not None:
                roots.append(root)
        # De-duplicate (two entries can lead to the same root); strongest first.
        seen: set[str] = set()
        unique: list[Hypothesis] = []
        for h in sorted(roots, key=lambda x: x.confidence, reverse=True):
            if h.service not in seen:
                seen.add(h.service)
                unique.append(h)
        return unique

    def _walk_to_root(self, entry: str, metrics: dict[str, ServiceMetrics]) -> Hypothesis | None:
        current = entry
        arrival_outcome: str | None = None
        visited: set[str] = set()
        path: list[str] = []
        while current not in visited:
            visited.add(current)
            path.append(current)
            m = metrics.get(current)
            if m is None:
                break
            failing = [
                (d, c)
                for d, c in m.failing_dep_totals().items()
                if c > 0 and d in metrics and not starved_caller(m, metrics[d])
            ]
            if failing:
                # Symptom here is explained by a downstream dependency; follow it,
                # remembering *how* it failed (timeout vs 5xx) to classify later.
                nxt = max(failing, key=lambda dc: dc[1])[0]
                arrival_outcome = m.dominant_outcome(nxt)
                current = nxt
                continue
            break

        m = metrics.get(current)
        if m is None:
            return None

        classified = self._classify(m, arrival_outcome)
        if classified is None:
            return None
        fault_type, confidence = classified
        return Hypothesis(
            service=current,
            fault_type=fault_type,
            confidence=confidence,
            rationale=(
                f"Traced {' -> '.join(path)}; {current} is the deepest service whose "
                f"failure is not explained by a failing downstream dependency "
                f"(error_rate={m.error_rate:.2f}, avg_latency={m.avg_latency_s:.2f}s, "
                f"arrived via {arrival_outcome or 'n/a'})."
            ),
            supporting_evidence=[f"metrics:{s}" for s in path],
        )

    def _classify(self, m: ServiceMetrics, arrival_outcome: str | None) -> tuple[str, float] | None:
        """Classify the root fault from the service's own signals, else from how
        its upstream caller observed it failing (timeout -> latency, 5xx -> error,
        conn_error / unreachable -> crash)."""
        if not m.reachable:
            return "crash", 0.8
        high_latency = m.avg_latency_s >= self._latency_threshold
        high_errors = m.error_rate >= self._error_threshold
        if high_latency and cpu_saturated(m):
            return "cpu", 0.75
        if high_latency and not high_errors:
            return "latency", min(0.9, 0.6 + m.avg_latency_s / 20.0)
        if high_errors:
            return "error", min(0.9, 0.5 + m.error_rate / 2.0)
        if high_latency:
            return "latency", 0.6
        # No own symptom: infer from how the upstream saw this dependency fail.
        if arrival_outcome == "timeout":
            return "latency", 0.7
        if arrival_outcome == "5xx":
            return "error", 0.65
        if arrival_outcome == "conn_error":
            return "crash", 0.6
        return None
