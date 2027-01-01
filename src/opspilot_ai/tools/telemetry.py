"""Telemetry tool: reads health, metrics, and logs from a service over HTTP.

Deterministic and provider-agnostic — every architecture uses this same tool to
gather grounded evidence. The simulator's ``sim_active_faults`` gauge is the
benchmark answer key and is therefore **never** read here; architectures must
infer the cause from ordinary signals (errors, latency, dependency outcomes),
exactly as a real on-call engineer would.
"""

from __future__ import annotations

import math
from typing import Any

import httpx
from prometheus_client.parser import text_string_to_metric_families
from pydantic import BaseModel, Field

# Operational endpoints that aren't business traffic; excluded from the metrics
# an architecture reasons over.
_INFRA_PATHS = frozenset({"/health", "/ready", "/metrics", "/_control/fault", "/_debug/logs"})


def log_messages(logs: list[Any]) -> list[str]:
    """Extract raw log message strings from log entries (dicts or plain strings),
    for deterministic signature matching."""
    return [str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in logs]


def format_log_lines(
    logs: list[dict[str, object]] | list[str], *, max_lines: int = 8, max_len: int = 160
) -> str:
    """Render log entries as a bounded, sanitized block for an LLM prompt (P11-1/5).

    Caps the number of lines and the length per line, and collapses whitespace —
    so re-collected log *contents* reach the model without blowing the context or
    smuggling multi-line injected instructions. Logs are untrusted data."""
    out: list[str] = []
    for entry in logs[:max_lines]:
        msg = entry.get("message", "") if isinstance(entry, dict) else entry
        clean = " ".join(str(msg).split())[:max_len]
        if clean:
            out.append(f"- {clean}")
    return "\n".join(out)


class ServiceMetrics(BaseModel):
    """Aggregated, business-traffic view of one service's metrics."""

    service: str
    reachable: bool = True
    total_requests: int = 0
    error_requests: int = 0
    avg_latency_s: float = 0.0
    # Cumulative Prometheus latency histogram components (business traffic). Kept
    # alongside the pre-computed average so a consumer can measure *fresh*
    # post-remediation latency as a delta between two snapshots (P12-1) — the
    # cumulative average cannot, since it is dominated by pre-incident history.
    latency_sum_s: float = 0.0
    latency_count: float = 0.0
    # When the service process started (Prometheus ``process_start_time_seconds``);
    # None if not exposed. A change proves a restart, so counters began again at 0.
    start_time_s: float | None = None
    # downstream dependency -> {outcome -> count} for non-ok outcomes.
    # Outcome matters: a 'timeout' to a dependency implies latency *there*,
    # a '5xx' implies an error there — even when that dependency's own request
    # was cancelled upstream and so never recorded in its metrics.
    dependency_failures: dict[str, dict[str, int]] = Field(default_factory=dict)

    @property
    def error_rate(self) -> float:
        return self.error_requests / self.total_requests if self.total_requests else 0.0

    def failing_dep_totals(self) -> dict[str, int]:
        return {dep: sum(outcomes.values()) for dep, outcomes in self.dependency_failures.items()}

    def dominant_outcome(self, dependency: str) -> str | None:
        outcomes = self.dependency_failures.get(dependency)
        if not outcomes:
            return None
        return max(outcomes, key=lambda k: outcomes[k])


class TelemetryTool:
    """Async client over the simulated services' HTTP telemetry surface."""

    def __init__(self, endpoints: dict[str, str], *, timeout_s: float = 5.0) -> None:
        self._endpoints = endpoints
        self._timeout = timeout_s

    def _base(self, service: str) -> str:
        return self._endpoints[service].rstrip("/")

    async def health(self, service: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{self._base(service)}/health")
        return {"status_code": resp.status_code, "body": resp.json()}

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{self._base(service)}/_debug/logs", params={"limit": limit})
        logs: list[dict[str, Any]] = resp.json().get("logs", [])
        return logs

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        # An unreachable service is not an error to swallow silently — it's a
        # signal (the service is down/crashed). Return it as such, never throw.
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(f"{self._base(service)}/metrics")
        except httpx.HTTPError:
            return ServiceMetrics(service=service, reachable=False)
        return self._parse_metrics(service, resp.text)

    @staticmethod
    def _parse_metrics(service: str, text: str) -> ServiceMetrics:
        total = 0
        errors = 0
        latency_sum = 0.0
        latency_count = 0.0
        start_time: float | None = None
        dep_failures: dict[str, dict[str, int]] = {}

        for family in text_string_to_metric_families(text):
            for sample in family.samples:
                name, labels, value = sample.name, sample.labels, sample.value
                if not math.isfinite(value):
                    continue  # NaN/Inf is valid Prometheus text but not a usable count
                business = labels.get("path") not in _INFRA_PATHS
                if name == "sim_http_requests_total" and business:
                    total += int(value)
                    if labels.get("status", "").startswith("5"):
                        errors += int(value)
                elif name == "sim_http_request_duration_seconds_sum" and business:
                    latency_sum += value
                elif name == "sim_http_request_duration_seconds_count" and business:
                    latency_count += value
                elif name == "process_start_time_seconds":
                    start_time = value
                elif name == "sim_dependency_requests_total" and labels.get("outcome") != "ok":
                    dep = labels.get("dependency", "unknown")
                    outcome = labels.get("outcome", "unknown")
                    dep_failures.setdefault(dep, {})
                    dep_failures[dep][outcome] = dep_failures[dep].get(outcome, 0) + int(value)

        avg_latency = latency_sum / latency_count if latency_count else 0.0
        return ServiceMetrics(
            service=service,
            total_requests=total,
            error_requests=errors,
            avg_latency_s=avg_latency,
            latency_sum_s=latency_sum,
            latency_count=latency_count,
            start_time_s=start_time,
            dependency_failures={d: o for d, o in dep_failures.items() if o},
        )
