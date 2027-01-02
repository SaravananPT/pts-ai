"""Deterministic fault-signature rules over metrics and log lines.

Shared by two deterministic (non-LLM) consumers:

* the remediation planner's **evidence validator** — an ``UNVALIDATED`` diagnosis
  may only drive remediation if its evidence *corroborates* the hypothesis
  (P11-4): model confidence alone never qualifies; and
* the ``V1PlusLogRules`` baseline (P11-8) — metric graph-walk plus known log
  signatures, to test whether LLM reasoning adds value beyond known signatures.

Log lines are untrusted input; they are only matched against fixed phrases, line by
line, never executed or interpreted as instructions.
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
        "heap space",
        "heap exhausted",
        "gc overhead",
        "memory limit",
    ),
    "cpu": ("cpu throttl", "cfs_throttled", "cpu pressure"),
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
        "http 429",
        "too many requests",
        "rate limit",
        "unhandled exception",
        "uncaught exception",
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

# Too short to match inside other text ("room").
_WHOLE_WORDS = frozenset({"oom"})

_CLASSIFY_ORDER = ("memory", "cpu", "crash", "latency", "error")

# A known phrase in one of these contexts reports no current fault. Dropping a real fault
# by mistake is the safe direction: the router then asks the LLM instead of the rules.
_NEGATED_BEFORE = re.compile(r"\b(?:no|not|without|zero|never|0)\s+(?:\w+\s+){0,2}$")
_ZERO_AFTER = re.compile(
    r"^\W*(?:(?:errors?|count(?:er)?|events?|is|was|at)\W+)*(?:0|none)\b(?![.\d])"
)
_NOT_NOW = re.compile(
    r"\b(?:resolved|recovered|succeeded|successfully|closed|fixed|cleared|archived?|"
    r"not (?:reached|exceeded|triggered)|within (?:target|limits?|normal|range|budget)|"
    r"non-critical|yesterday|last (?:hour|night|week|month)|runbook|postmortem|"
    r"staging only|sandbox)\b|:\s*(?:valid|ok)\b"
)
_HEAP_USED = re.compile(r"\bheap (?:usage|used)\D{0,4}(\d+)\s?%")
_LOAD = re.compile(r"\bload average\D{0,3}(\d+(?:\.\d+)?) on (\d+) cores?")


def line_faults(line: str) -> set[str]:
    """Every fault type this one log line reports as happening now."""
    text = line.lower()
    if _NOT_NOW.search(text):
        return set()
    found: set[str] = set()
    for fault, signatures in LOG_SIGNATURES.items():
        for sig in signatures:
            pattern = rf"\b{sig}\b" if sig in _WHOLE_WORDS else re.escape(sig)
            if any(
                not _NEGATED_BEFORE.search(text[: m.start()])
                and not _ZERO_AFTER.search(text[m.end() :])
                for m in re.finditer(pattern, text)
            ):
                found.add(fault)
                break
    if (heap := _HEAP_USED.search(text)) and int(heap[1]) >= 90:
        found.add("memory")
    if (load := _LOAD.search(text)) and float(load[1]) > float(load[2]):
        found.add("cpu")
    return found


def log_faults(logs: Iterable[str]) -> set[str]:
    """Every fault type reported in the logs. More than one means they disagree."""
    return {f for entry in logs for line in entry.splitlines() for f in line_faults(line)}


def classify_logs(logs: Iterable[str]) -> str | None:
    """Return the most specific fault_type reported in the logs, or None."""
    found = log_faults(logs)
    return next((f for f in _CLASSIFY_ORDER if f in found), None)


# Lines every healthy service writes, and a caller's own note that a call failed (the
# metrics already count those). They say nothing new about the cause.
_ROUTINE = re.compile(
    r"^(?:get|post|put) \S+ 2\d\d in \d{1,3}ms$|\b(?:probe|ping)\b.*\bok$|"
    r"\bcall to \S+ (?:failed|intermittently)|\b(?:unchanged|refreshed|no change|re-established)\b|"
    r"\b(?:finished|completed)\b"
)


def unexplained_lines(logs: Iterable[str]) -> list[str]:
    """Lines that are neither routine, nor old news, nor a fault the rules know."""
    return [
        line
        for entry in logs
        for line in entry.splitlines()
        if line.strip()
        and not line_faults(line)
        and not _ROUTINE.search(line.lower().strip("- "))
        and not _NOT_NOW.search(line.lower())
    ]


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
