"""Deterministic fault-signature rules over metrics and log lines.

Shared by two deterministic (non-LLM) consumers:

* the remediation planner's **evidence validator** — an ``UNVALIDATED`` diagnosis
  may only drive remediation if its evidence *corroborates* the hypothesis
  (P11-4): model confidence alone never qualifies; and
* the ``V1PlusLogRules`` baseline (P11-8) — metric graph-walk plus known log
  signatures, to test whether LLM reasoning adds value beyond known signatures.

Log lines are untrusted input; matching is plain substring containment, never
executed or interpreted as instructions.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from opspilot_ai.tools.telemetry import ServiceMetrics

# Known DevOps log signatures -> the base fault_type they indicate. Ordered by
# specificity when classifying (memory/cpu/crash are more specific than the
# generic error/latency buckets).
LOG_SIGNATURES: dict[str, tuple[str, ...]] = {
    "memory": (
        "oom",
        "oomkill",
        "out of memory",
        "heap",
        "gc overhead",
        "memory limit",
    ),
    "cpu": ("cpu throttl", "cfs_throttled", "load average", "cpu pressure"),
    "crash": (
        "no such host",
        "name resolution",
        "connection refused",
        "connection reset",
        "no route to host",
        "i/o timeout",
        "restarting pod",
        "liveness probe failed",
        "circuit breaker open",
    ),
    "latency": (
        "slow query",
        "lock wait timeout",
        "queue depth",
        "cache stampede",
        "p99 latency",
        "timeout acquiring",
        "connection pool exhausted",
        "allocation stalls",
    ),
    "error": (
        "no space left",
        "x509",
        "certificate has expired",
        "429",
        "too many requests",
        "rate limit",
        "exception",
        "nullpointer",
        "too many open files",
        "invalid configuration",
        "missing required env",
        "does not exist",
        "schema mismatch",
        "clock skew",
        "invalid credentials",
        "returning 500",
    ),
}

# Too short to match inside other text ("room", or "429" inside a longer number).
_WHOLE_WORDS = frozenset({"oom", "429"})

_CLASSIFY_ORDER = ("memory", "cpu", "crash", "latency", "error")


def classify_logs(logs: Iterable[str]) -> str | None:
    """Return the fault_type whose signature appears in the logs, or None."""
    text = " ".join(logs).lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    for fault in _CLASSIFY_ORDER:
        if any(sig in (words if sig in _WHOLE_WORDS else text) for sig in LOG_SIGNATURES[fault]):
            return fault
    return None


def metrics_support(
    fault: str,
    m: ServiceMetrics,
    *,
    error_rate_threshold: float = 0.2,
    latency_threshold_s: float = 1.0,
) -> bool:
    """Do this service's *metrics* corroborate the claimed fault?

    Memory is NOT corroborated here: services do not publish their limit, so only a log
    signature can justify it. CPU is, when the service publishes its CPU time.
    """
    if fault == "crash":
        return not m.reachable
    if fault == "error":
        return m.error_rate >= error_rate_threshold
    if fault == "latency":
        return m.avg_latency_s >= latency_threshold_s
    if fault == "cpu":
        return cpu_saturated(m) and m.avg_latency_s >= latency_threshold_s
    return False


def starved_caller(caller: ServiceMetrics, dependency: ServiceMetrics) -> bool:
    """Is the caller too busy to hear its dependency, rather than let down by it?

    A service with no CPU left times out on perfectly good dependencies. Its own numbers
    explain the failure when the dependency answers, is fast and returns no errors."""
    return (
        metrics_support("cpu", caller)
        and dependency.reachable
        and not dependency.unreadable
        and not any(metrics_support(f, dependency) for f in ("error", "latency"))
        and not dependency.dependency_failures
    )


def cpu_saturated(m: ServiceMetrics) -> bool:
    """Most of a core or more. Only meaningful together with slow responses: a large
    multi-core service can use this much while perfectly healthy."""
    return m.cpu_cores is not None and m.cpu_cores >= 0.8
