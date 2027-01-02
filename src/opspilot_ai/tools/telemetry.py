"""Telemetry tool: reads health, metrics, and logs from a service over HTTP.

Deterministic and provider-agnostic — every architecture uses this same tool to
gather grounded evidence. The simulator's ``sim_active_faults`` gauge is the
benchmark answer key and is therefore **never** read here; architectures must
infer the cause from ordinary signals (errors, latency, dependency outcomes),
exactly as a real on-call engineer would.
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import httpx
from prometheus_client.parser import text_string_to_metric_families
from pydantic import BaseModel, Field

from opspilot_ai.guardrails.redaction import redact, redact_value

# Operational endpoints that aren't business traffic; excluded from the metrics
# an architecture reasons over.
_INFRA_PATHS = frozenset({"/health", "/ready", "/metrics", "/_control/fault", "/_debug/logs"})


_LOG_METADATA = frozenset(
    {"timestamp", "time", "ts", "trace_id", "span_id", "request_id", "level", "service", "logger"}
)


def _log_text(entry: object) -> str:
    """The readable part of a log entry. Structured entries without a ``message`` are
    shown as ``event key=value``; ids and timestamps are left out, because their random
    digits can look like an error code."""
    if not isinstance(entry, dict):
        return str(entry)
    if "message" in entry:
        return str(entry["message"])
    fields = [
        f"{k}={v}" for k, v in entry.items() if k != "event" and str(k).lower() not in _LOG_METADATA
    ]
    return " ".join([str(entry.get("event", "")), *fields]).strip()


def log_messages(logs: list[Any]) -> list[str]:
    """Extract raw log message strings from log entries (dicts or plain strings),
    for deterministic signature matching. Secrets and personal data are removed."""
    return [redact(_log_text(e)) for e in logs]


def format_log_lines(
    logs: list[dict[str, object]] | list[str], *, max_lines: int = 8, max_len: int = 160
) -> str:
    """Render log entries as a bounded, sanitized block for an LLM prompt (P11-1/5).

    Caps the number of lines and the length per line, and collapses whitespace —
    so re-collected log *contents* reach the model without blowing the context or
    smuggling multi-line injected instructions. Logs are untrusted data."""
    out: list[str] = []
    for entry in logs[:max_lines]:
        # Redact before cutting, so a secret cannot survive as a half-matched prefix.
        clean = " ".join(redact(_log_text(entry)).split())[:max_len]
        if clean:
            out.append(f"- {clean}")
    return "\n".join(out)


class ServiceMetrics(BaseModel):
    """Aggregated, business-traffic view of one service's metrics."""

    service: str
    reachable: bool = True
    # It answered, but not with metrics we can read. Unknown, not healthy and not down.
    unreadable: bool = False
    # Standard Prometheus process metric, and the cores used during the window. None when
    # the service does not publish it or there was no window to measure over.
    cpu_seconds: float | None = None
    cpu_cores: float | None = None
    memory_bytes: float | None = None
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


_FAMILIES = frozenset({"http_requests", "http_requests_total", "http_request_duration_seconds"})
# One window serves a whole diagnosis; a later re-check takes a fresh one.
_WINDOW_REUSE_S = 15.0


def _delta(before: ServiceMetrics, after: ServiceMetrics, elapsed_s: float = 0) -> ServiceMetrics:
    """What happened between two readings of the same service."""
    restarted = (
        after.total_requests < before.total_requests
        or after.latency_count < before.latency_count
        or (before.start_time_s is not None and before.start_time_s != after.start_time_s)
    )
    if not after.reachable or after.unreadable:
        return after
    if before.reachable and not before.unreadable and restarted:
        return after  # counters began again, so they ARE recent
    if not before.reachable or before.unreadable:
        before = after  # no baseline: old totals must not pass for recent failures
    total = after.total_requests - before.total_requests
    failures = {
        dep: changed
        for dep, outcomes in after.dependency_failures.items()
        if (
            changed := {
                o: n - before.dependency_failures.get(dep, {}).get(o, 0)
                for o, n in outcomes.items()
                if n > before.dependency_failures.get(dep, {}).get(o, 0)
            }
        )
    }
    seconds = after.latency_sum_s - before.latency_sum_s
    count = after.latency_count - before.latency_count
    cores = None
    if (
        elapsed_s > 0
        and before is not after
        and before.cpu_seconds is not None
        and after.cpu_seconds is not None
    ):
        cores = max(0.0, after.cpu_seconds - before.cpu_seconds) / elapsed_s
    return after.model_copy(
        update={
            "total_requests": total,
            "error_requests": max(0, after.error_requests - before.error_requests),
            "latency_sum_s": seconds,
            "latency_count": count,
            "cpu_cores": cores,
            "avg_latency_s": seconds / count if count > 0 else 0.0,
            "dependency_failures": failures,
        }
    )


class TelemetryTool:
    """Async client over the services' HTTP telemetry surface.

    Prometheus counters run from process start, so read once they describe the whole
    life of a service: errors from last week look like errors now. With ``window_s``
    the tool samples every service twice and reports only what changed in between.
    Without it (the default) callers get the raw counters and do their own deltas."""

    def __init__(
        self, endpoints: dict[str, str], *, timeout_s: float = 5.0, window_s: float = 0.0
    ) -> None:
        self._endpoints = endpoints
        self._timeout = timeout_s
        self._window = window_s
        self._recent: tuple[float, dict[str, ServiceMetrics]] | None = None
        self._lock = asyncio.Lock()

    def _base(self, service: str) -> str:
        return self._endpoints[service].rstrip("/")

    async def health(self, service: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{self._base(service)}/health")
        return {"status_code": resp.status_code, "body": resp.json()}

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                resp = await client.get(
                    f"{self._base(service)}/_debug/logs", params={"limit": limit}
                )
                body = resp.json() if resp.status_code == 200 else {}
            except (httpx.HTTPError, ValueError):
                return []  # a crashed service cannot serve its logs; that must not stop us
        logs = body.get("logs", []) if isinstance(body, dict) else []
        if not isinstance(logs, list):
            return []
        # Redacted here, where logs enter, so no consumer (rules, LLM, MCP, storage) can
        # see a secret. The simulation's fault-control lines name the injected fault,
        # which is the answer key, so they are dropped like its gauge is.
        return [
            redact_value(e)
            for e in logs
            if not (
                isinstance(e, dict)
                and (
                    str(e.get("event", "")).startswith("fault.")
                    or e.get("path") == "/_control/fault"
                )
            )
        ]

    def refresh(self) -> None:
        """The next read measures a new window, for an investigator asking again."""
        self._recent = None

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        if self._window <= 0:
            return await self._read(service)
        async with self._lock:  # all services share one window, so N services wait once
            if self._recent is None or time.monotonic() - self._recent[0] > _WINDOW_REUSE_S:
                names = list(self._endpoints)
                started = time.monotonic()
                before = await asyncio.gather(*(self._read(n) for n in names))
                if any(m.reachable for m in before):
                    await asyncio.sleep(self._window)
                elapsed = time.monotonic() - started
                after = await asyncio.gather(*(self._read(n) for n in names))
                self._recent = (
                    time.monotonic(),
                    {
                        n: _delta(a, b, elapsed)
                        for n, a, b in zip(names, before, after, strict=True)
                    },
                )
            return self._recent[1][service]

    async def _read(self, service: str) -> ServiceMetrics:
        # An unreachable service is not an error to swallow silently — it's a
        # signal (the service is down/crashed). Return it as such, never throw.
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(f"{self._base(service)}/metrics")
        except httpx.HTTPError:
            return ServiceMetrics(service=service, reachable=False)
        if resp.status_code >= 500:
            return ServiceMetrics(service=service, reachable=False)
        if resp.status_code != 200:  # wrong address or no permission: we are blind, it is not down
            return ServiceMetrics(service=service, unreadable=True)
        try:
            return self._parse_metrics(service, resp.text)
        except ValueError:
            return ServiceMetrics(service=service, unreadable=True)

    @staticmethod
    def _parse_metrics(service: str, text: str) -> ServiceMetrics:
        total = 0
        errors = 0
        latency_sum = 0.0
        latency_count = 0.0
        start_time: float | None = None
        cpu_seconds: float | None = None
        memory: float | None = None
        dep_failures: dict[str, dict[str, int]] = {}

        seen = False
        for family in text_string_to_metric_families(text):
            seen = seen or family.name.removeprefix("sim_") in _FAMILIES
            for sample in family.samples:
                name = sample.name.removeprefix("sim_")  # the simulation's own prefix
                labels, value = sample.labels, sample.value
                if not math.isfinite(value):
                    continue  # NaN/Inf is valid Prometheus text but not a usable count
                business = labels.get("path") not in _INFRA_PATHS
                if name == "http_requests_total" and business:
                    total += int(value)
                    if labels.get("status", labels.get("code", "")).startswith("5"):
                        errors += int(value)
                elif name == "http_request_duration_seconds_sum" and business:
                    latency_sum += value
                elif name == "http_request_duration_seconds_count" and business:
                    latency_count += value
                elif name == "process_cpu_seconds_total":
                    cpu_seconds = value
                elif name == "process_resident_memory_bytes":
                    memory = value
                elif name == "process_start_time_seconds":
                    start_time = value
                elif name == "dependency_requests_total" and labels.get("outcome") != "ok":
                    dep = labels.get("dependency", "unknown")
                    outcome = labels.get("outcome", "unknown")
                    dep_failures.setdefault(dep, {})
                    dep_failures[dep][outcome] = dep_failures[dep].get(outcome, 0) + int(value)

        avg_latency = latency_sum / latency_count if latency_count else 0.0
        return ServiceMetrics(
            service=service,
            unreadable=not seen,  # valid text, but none of the metrics we need
            total_requests=total,
            error_requests=errors,
            avg_latency_s=avg_latency,
            latency_sum_s=latency_sum,
            latency_count=latency_count,
            start_time_s=start_time,
            cpu_seconds=cpu_seconds,
            memory_bytes=memory,
            dependency_failures={d: o for d, o in dep_failures.items() if o},
        )
