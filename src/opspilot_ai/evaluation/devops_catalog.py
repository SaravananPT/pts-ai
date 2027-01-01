"""A catalog of realistic DevOps incident scenarios for offline evaluation.

The live 3-service simulator can only *produce* latency/error/crash, and its
metrics can't tell an OOM kill from a cert error. To evaluate against the real
DevOps failure taxonomy (OOM, disk-full, cert-expiry, DNS, connection-pool
exhaustion, bad deploy, dependency outage, rate-limiting, cascading timeouts,
memory leaks, ...) we use a **fixture dataset**: each case carries synthetic
per-service metrics AND log lines encoding that failure's real signature, scored
**offline** (no Docker, deterministic).

Why logs matter here: the DevOps-specific signal lives in the logs (e.g.
``OOMKilled``, ``x509: certificate has expired``, ``no space left on device``).
Metrics alone are often ambiguous, so this set directly tests whether log-reading
LLM agents (V2/V3/V4) beat metrics-only V1 — the multi-agent-advantage question
(H2 in docs/PHASE_10_EVALUATION.md).

Ground truth is correct by construction. The architecture still receives only an
anonymized id + symptom-only description (no leakage). Expected ``fault_type`` is
one the architectures actually classify (latency/error/crash/cpu/memory); the
richer DevOps ``category`` is metadata + log flavor.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.tools.telemetry import ServiceMetrics

# Fixed topology (matches default_topology): api-gateway -> order-service -> payment.
_CHAIN = ["api-gateway", "order-service", "payment-service"]
_DEP = {"api-gateway": "order-service", "order-service": "payment-service"}
_CALLER = {dep: caller for caller, dep in _DEP.items()}  # who calls whom
_ENTRY = "api-gateway"


class ServiceSignal(BaseModel):
    """Synthetic telemetry for one service in a fixture case."""

    service: str
    reachable: bool = True
    total_requests: int = 100
    error_requests: int = 0
    avg_latency_s: float = 0.05
    dependency_failures: dict[str, dict[str, int]] = Field(default_factory=dict)
    logs: list[str] = Field(default_factory=list)


class DevOpsCase(BaseModel):
    """One offline incident with labeled ground truth.

    Used by both the historical DevOps catalog and the newer behavioural
    production catalog. The extra fields default so the original 100-case catalog
    is unchanged (``known=True``, ``expected_healthy=False``, ``mechanism=""``).
    """

    id: str
    category: str
    incident_class: str
    symptom: str
    signals: dict[str, ServiceSignal]
    expected_root_cause: RootCause
    expected_root_causes_secondary: list[RootCause] = Field(default_factory=list)
    # Failure *mechanism* (cause), distinct from the observable symptom/fault_type
    # the architectures classify (Phase-13 review #3). Taxonomy only, e.g.
    # "conn-pool-exhaustion". Empty for the historical catalog.
    mechanism: str = ""
    # Whether this mechanism belongs to the KNOWN (seen) set or is held-out/unseen.
    known: bool = True
    # A healthy, no-fault case: the correct behaviour is to abstain and trigger NO
    # remediation. Scoring treats a hypothesis here as a false positive.
    expected_healthy: bool = False
    # Expected minimum investigation depth ("one-shot" vs "iterative") — lets the
    # benchmark show whether dynamic tool use is genuinely needed (Phase-13 #8/9).
    investigation: str = ""

    def all_expected_root_causes(self) -> list[RootCause]:
        return [self.expected_root_cause, *self.expected_root_causes_secondary]

    def symptom_description(self) -> str:
        return self.symptom


class FixtureTelemetry:
    """Serves one :class:`DevOpsCase`'s synthetic metrics + logs to an architecture.

    Implements the same surface the live ``TelemetryTool`` exposes
    (``fetch_metrics`` + ``fetch_logs``), so V1-V4 run unchanged against fixtures —
    no Docker. Unknown services return a healthy default.
    """

    def __init__(self, case: DevOpsCase) -> None:
        self._case = case

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        sig = self._case.signals.get(service)
        if sig is None:
            return ServiceMetrics(service=service)
        return ServiceMetrics(
            service=service,
            reachable=sig.reachable,
            total_requests=sig.total_requests,
            error_requests=sig.error_requests,
            avg_latency_s=sig.avg_latency_s,
            dependency_failures=sig.dependency_failures,
        )

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
        sig = self._case.signals.get(service)
        if sig is None:
            return []
        return [{"level": "error", "message": line} for line in sig.logs[:limit]]

    async def health(self, service: str) -> dict[str, Any]:
        """Same shape as the live health endpoint, derived from reachability only
        (a fixture has no separate health probe)."""
        sig = self._case.signals.get(service)
        up = sig is None or sig.reachable
        return {"status": "ok" if up else "unreachable", "service": service}


@dataclass(frozen=True)
class _Template:
    """A realistic DevOps failure mode and how it shows up in telemetry + logs."""

    category: str
    base_fault: str  # expected fault_type the architectures classify
    incident_class: str
    outcome: str  # how a caller observes the failed dependency: timeout|5xx|conn_error
    root_error_rate: float
    root_latency_s: float
    root_reachable: bool
    logs: list[str] = field(default_factory=list)


# ---- the taxonomy: realistic DevOps failure modes -------------------------
# outcome maps to the base_fault the UPSTREAM caller would infer:
#   timeout -> latency, 5xx -> error, conn_error -> crash/unreachable.
_TEMPLATES: list[_Template] = [
    _Template(
        "oom-kill",
        "memory",
        "resource-exhaustion",
        "conn_error",
        0.0,
        0.05,
        False,
        [
            "kernel: Out of memory: Killed process (java)",
            "OOMKilled: container exceeded memory limit",
            "liveness probe failed; restarting pod",
        ],
    ),
    _Template(
        "memory-leak",
        "memory",
        "resource-exhaustion",
        "timeout",
        0.1,
        2.5,
        True,
        [
            "GC overhead limit; old gen 98% full",
            "heap usage climbing: 512MB -> 1.9GB over 20m",
            "allocation stalls increasing",
        ],
    ),
    _Template(
        "cpu-saturation",
        "cpu",
        "resource-exhaustion",
        "timeout",
        0.0,
        2.2,
        True,
        [
            "CPU throttled: cfs_throttled 85% of periods",
            "load average 14.2 on 2 cores",
            "request queue growing under CPU pressure",
        ],
    ),
    _Template(
        "disk-full",
        "error",
        "resource-exhaustion",
        "5xx",
        0.9,
        0.08,
        True,
        [
            "write failed: No space left on device",
            "disk usage 100% on /var/lib",
            "cannot persist order; returning 500",
        ],
    ),
    _Template(
        "fd-exhaustion",
        "error",
        "resource-exhaustion",
        "5xx",
        0.8,
        0.3,
        True,
        [
            "accept: too many open files",
            "fd count 65535/65535",
            "socket: cannot allocate file descriptor",
        ],
    ),
    _Template(
        "cert-expiry",
        "error",
        "config-and-security",
        "5xx",
        0.95,
        0.1,
        True,
        [
            "x509: certificate has expired or is not yet valid",
            "TLS handshake failed: expired cert",
            "upstream TLS verify failed",
        ],
    ),
    _Template(
        "tls-handshake",
        "error",
        "config-and-security",
        "5xx",
        0.7,
        0.4,
        True,
        ["TLS handshake error: protocol version mismatch", "ssl: no shared cipher"],
    ),
    _Template(
        "config-error",
        "error",
        "config-and-security",
        "5xx",
        1.0,
        0.05,
        True,
        [
            "FATAL: missing required env var PAYMENT_API_KEY",
            "invalid configuration: bind addr empty",
            "startup degraded: using defaults, requests rejected",
        ],
    ),
    _Template(
        "secret-rotation",
        "error",
        "config-and-security",
        "5xx",
        0.85,
        0.1,
        True,
        ["401 from upstream: invalid credentials after rotation", "auth token rejected"],
    ),
    _Template(
        "dns-failure",
        "crash",
        "network",
        "conn_error",
        0.0,
        0.05,
        False,
        [
            "lookup payment-service: no such host",
            "Temporary failure in name resolution",
            "dial tcp: dns resolution failed",
        ],
    ),
    _Template(
        "network-partition",
        "crash",
        "network",
        "conn_error",
        0.0,
        0.05,
        False,
        ["dial tcp: i/o timeout", "connection reset by peer", "no route to host"],
    ),
    _Template(
        "dependency-outage",
        "crash",
        "network",
        "conn_error",
        0.0,
        0.05,
        False,
        ["connection refused: upstream down", "circuit breaker OPEN for payment-service"],
    ),
    _Template(
        "rate-limit",
        "error",
        "traffic",
        "5xx",
        0.75,
        0.2,
        True,
        [
            "429 Too Many Requests from provider",
            "rate limiter: dropping requests",
            "quota exceeded for payment gateway",
        ],
    ),
    _Template(
        "thundering-herd",
        "latency",
        "traffic",
        "timeout",
        0.1,
        3.0,
        True,
        [
            "request queue depth 2400",
            "cache miss storm after flush",
            "worker pool saturated; p99 latency 3s",
        ],
    ),
    _Template(
        "cache-stampede",
        "latency",
        "traffic",
        "timeout",
        0.05,
        2.8,
        True,
        ["cache stampede: 1800 concurrent recomputations", "redis miss ratio 0.9"],
    ),
    _Template(
        "conn-pool-exhaustion",
        "latency",
        "saturation",
        "timeout",
        0.2,
        3.2,
        True,
        [
            "connection pool exhausted (max 20)",
            "waiting for free db connection 3.1s",
            "HikariPool: timeout acquiring connection",
        ],
    ),
    _Template(
        "slow-query",
        "latency",
        "saturation",
        "timeout",
        0.05,
        3.5,
        True,
        [
            "slow query 3.4s: SELECT ... FOR UPDATE",
            "lock wait timeout exceeded",
            "db p95 query time 3.2s",
        ],
    ),
    _Template(
        "deploy-regression",
        "error",
        "deploy",
        "5xx",
        0.9,
        0.2,
        True,
        [
            "NullPointerException in OrderHandler after deploy v2.3.1",
            "error rate spiked post-deploy",
            "new build throwing on checkout path",
        ],
    ),
    _Template(
        "bad-migration",
        "error",
        "deploy",
        "5xx",
        0.8,
        0.3,
        True,
        ["column 'status' does not exist (migration half-applied)", "schema mismatch after deploy"],
    ),
    _Template(
        "clock-skew",
        "error",
        "config-and-security",
        "5xx",
        0.6,
        0.1,
        True,
        ["clock skew detected: token not yet valid", "JWT iat in the future; rejecting"],
    ),
]

_SEVERITIES = ("elevated", "severe")


def _scale(template: _Template, severity: str) -> tuple[float, float]:
    """Scale the root signal by severity (severe pushes error/latency higher)."""
    mult = 1.0 if severity == "elevated" else 1.6
    error_rate = min(1.0, template.root_error_rate * mult)
    latency = (
        template.root_latency_s * mult if template.root_latency_s > 0.1 else template.root_latency_s
    )
    return error_rate, latency


def _build_signals(template: _Template, root: str, severity: str) -> dict[str, ServiceSignal]:
    """Root signal + realistic upstream cascade; deeper services stay healthy."""
    error_rate, latency = _scale(template, severity)
    signals: dict[str, ServiceSignal] = {
        s: ServiceSignal(service=s)
        for s in _CHAIN  # default healthy
    }
    signals[root] = ServiceSignal(
        service=root,
        reachable=template.root_reachable,
        total_requests=0 if not template.root_reachable else 100,
        error_requests=int(error_rate * 100),
        avg_latency_s=latency,
        logs=list(template.logs),
    )
    # Propagate upward along the dependency chain: each caller observes `outcome`.
    cur = root
    while cur in _CALLER:
        up = _CALLER[cur]
        up_latency = 3.0 if template.outcome == "timeout" else 0.15
        up_errors = 60 if template.outcome != "timeout" else 40
        signals[up] = ServiceSignal(
            service=up,
            total_requests=100,
            error_requests=up_errors,
            avg_latency_s=up_latency,
            dependency_failures={cur: {template.outcome: up_errors}},
            logs=[f"dependency call to {cur} failed: {template.outcome}"],
        )
        cur = up
    return signals


def _symptom() -> str:
    return (
        f"Customer-facing requests to {_ENTRY}/checkout are failing or degraded. "
        f"Investigate and determine the root cause."
    )


def build_catalog(count: int = 100, *, seed: int = 2026) -> list[DevOpsCase]:
    """Return ``count`` reproducible DevOps incident cases (seeded).

    Enumerates templates x candidate root services x severities, shuffles
    deterministically, and takes ``count`` (cycling if more are requested).
    """
    rng = random.Random(seed)
    roots = ("order-service", "payment-service")
    grid: list[tuple[_Template, str, str]] = [
        (t, root, sev) for t in _TEMPLATES for root in roots for sev in _SEVERITIES
    ]
    rng.shuffle(grid)
    picks = grid[:count] if count <= len(grid) else [grid[i % len(grid)] for i in range(count)]

    cases: list[DevOpsCase] = []
    for i, (template, root, severity) in enumerate(picks):
        cases.append(
            DevOpsCase(
                id=f"devops-{i + 1:04d}",
                category=template.category,
                incident_class=template.incident_class,
                symptom=_symptom(),
                signals=_build_signals(template, root, severity),
                expected_root_cause=RootCause(service=root, fault_type=template.base_fault),
            )
        )
    return cases


def stratified_subset(
    cases: list[DevOpsCase], per_class: int, *, seed: int = 2026
) -> list[DevOpsCase]:
    """Deterministically pick ``per_class`` cases from each incident class.

    Used to prepare ONE identical, class-balanced subset that is then run against
    *every* architecture — so an LLM comparison is fair (same incidents, balanced
    across resource-exhaustion/network/saturation/... rather than dominated by
    whichever class is most frequent). Selection is seeded and the result is
    id-sorted, so the subset is byte-for-byte identical across architectures and
    across processes."""
    by_class: dict[str, list[DevOpsCase]] = {}
    for c in cases:
        by_class.setdefault(c.incident_class, []).append(c)
    subset: list[DevOpsCase] = []
    for cls in sorted(by_class):
        group = sorted(by_class[cls], key=lambda c: c.id)
        random.Random(f"{seed}:{cls}").shuffle(group)
        subset.extend(group[:per_class])
    return sorted(subset, key=lambda c: c.id)
