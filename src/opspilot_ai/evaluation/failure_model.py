"""Behavioural failure-signal model — derive telemetry from a mechanism, not keywords.

The original DevOps catalog pastes a fixed log substring per fault, which a rule
engine can match by lookup. This module instead treats each incident as a
*failure mechanism* and **derives** its observable telemetry: error/latency
sampled from distributions, a cascade propagated up the dependency chain, benign
operational **noise** mixed in, optional **telemetry gaps** (services that emit
partial or no data), and log lines sampled with variety from a per-mechanism
corpus. Same seed → same output (reproducible); different seed → different
wording and magnitudes (not a single fixed keyword).

Two deliberate design choices from the Phase-13 review:

* **Fair, not rigged.** Held-out mechanisms are realistic production failures with
  varied wording — they are *not* engineered to dodge `tools/signatures.py`. Some
  held-out logs may coincidentally contain a known phrase; that is acceptable and
  fair. We measure where known limits bite, we do not manufacture them.
* **Mechanism ≠ symptom.** Each mechanism carries both its *cause* (`mechanism`,
  e.g. ``conn-pool-exhaustion``) and the *observable symptom* an architecture
  classifies (`symptom` ∈ latency/error/cpu/memory/crash, e.g. ``latency``).
  Many mechanisms share a symptom (conn-pool and slow-query both present as
  latency); the benchmark scores the symptom exactly and reports the mechanism as
  taxonomy, since the architectures' output contract is symptom-level.

Output is a ``dict[str, ServiceSignal]`` over the fixed 3-service chain, consumed
unchanged by the offline ``FixtureTelemetry`` — no Docker, no new framework.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from opspilot_ai.evaluation.devops_catalog import ServiceSignal

# Fixed topology, matching default_topology and the DevOps catalog.
CHAIN = ["api-gateway", "order-service", "payment-service"]
_DEP = {"api-gateway": "order-service", "order-service": "payment-service"}
_CALLER = {dep: caller for caller, dep in _DEP.items()}
ENTRY = "api-gateway"

# Benign operational log lines, mixed into every service so the signal is
# embedded in realistic clutter rather than standing alone.
_NOISE = (
    "GET /health 200 in 2ms",
    "readiness probe ok",
    "config checksum unchanged; no reload",
    "metrics scrape completed in 11ms",
    "GET /checkout 200 in 42ms",
    "background compaction finished",
    "keepalive ping to peer ok",
    "feature flag snapshot refreshed",
)


@dataclass(frozen=True)
class FailureMechanism:
    """A production failure mode and how it manifests in telemetry.

    ``mechanism`` is the *cause* (taxonomy label); ``symptom`` is the *observable
    fault_type* an architecture classifies. ``held_out`` marks a mechanism kept
    out of the known set for the known-vs-unseen split — it does NOT change how
    realistic the logs are.
    """

    mechanism: str
    symptom: str  # latency | error | cpu | memory | crash
    incident_class: str
    held_out: bool
    # How an upstream caller observes the failed dependency.
    outcome: str  # timeout | 5xx | conn_error
    root_reachable: bool
    base_error_rate: float
    base_latency_s: float
    logs: tuple[str, ...]
    # Which observability is missing for this mechanism (pipeline gaps / dark host).
    telemetry_gap: str = "none"  # none | root_logs | root_all | mid_all
    # Flag mechanisms whose behaviour is fundamentally time-varying; a single
    # snapshot approximates it with progression lines in the corpus (documented
    # limitation).
    temporal: bool = False
    tags: tuple[str, ...] = field(default_factory=tuple)


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _sample_error_rate(rng: random.Random, base: float, mult: float) -> float:
    if base <= 0.0:
        return 0.0
    return _clamp(base * mult + rng.uniform(-0.08, 0.08))


def _sample_latency(rng: random.Random, base: float, mult: float) -> float:
    """Lognormal-ish jitter so latencies have a realistic right tail."""
    if base <= 0.1:
        return round(base + rng.uniform(0.0, 0.03), 3)
    return round(base * mult * math.exp(rng.gauss(0.0, 0.22)), 3)


def _pick_logs(rng: random.Random, pool: tuple[str, ...], k: int = 3) -> list[str]:
    chosen = rng.sample(list(pool), min(k, len(pool)))
    noise = rng.sample(list(_NOISE), rng.randint(1, 2))
    lines = chosen + noise
    rng.shuffle(lines)
    return lines


def emit_signals(
    mech: FailureMechanism, root: str, severity: str, rng: random.Random
) -> dict[str, ServiceSignal]:
    """Derive the full-chain telemetry for one mechanism occurrence.

    Builds the root service's signal from sampled magnitudes + varied logs, then
    propagates an observed-failure cascade up to each caller, then applies the
    mechanism's telemetry-gap profile. Deterministic for a given ``rng`` seed.
    """
    mult = 1.0 if severity == "elevated" else 1.6
    error_rate = _sample_error_rate(rng, mech.base_error_rate, mult)
    latency = _sample_latency(rng, mech.base_latency_s, mult)

    signals: dict[str, ServiceSignal] = {
        s: ServiceSignal(service=s, logs=rng.sample(list(_NOISE), 1)) for s in CHAIN
    }
    signals[root] = ServiceSignal(
        service=root,
        reachable=mech.root_reachable,
        total_requests=0 if not mech.root_reachable else 100,
        error_requests=0 if not mech.root_reachable else int(error_rate * 100),
        avg_latency_s=latency,
        logs=_pick_logs(rng, mech.logs),
    )

    # Propagate upward: each caller observes `outcome` on its downstream call.
    cur = root
    while cur in _CALLER:
        up = _CALLER[cur]
        up_latency = _sample_latency(rng, 3.0, mult) if mech.outcome == "timeout" else 0.15
        base_up = 40 if mech.outcome == "timeout" else 60
        up_errors = int(_clamp(base_up + rng.randint(-8, 8), 0, 100))
        signals[up] = ServiceSignal(
            service=up,
            total_requests=100,
            error_requests=up_errors,
            avg_latency_s=up_latency,
            dependency_failures={cur: {mech.outcome: up_errors}},
            logs=[f"dependency call to {cur} failed: {mech.outcome}", *rng.sample(list(_NOISE), 1)],
        )
        cur = up

    _apply_gap(mech.telemetry_gap, root, signals)
    return signals


def _apply_gap(gap: str, root: str, signals: dict[str, ServiceSignal]) -> None:
    """Blank out observability to model pipeline gaps / dark hosts."""
    if gap == "root_logs":
        signals[root] = signals[root].model_copy(update={"logs": []})
    elif gap == "root_all":
        signals[root] = signals[root].model_copy(
            update={"logs": [], "total_requests": 0, "error_requests": 0, "avg_latency_s": 0.0}
        )
    elif gap == "mid_all":
        mid = "order-service"
        if mid != root:
            signals[mid] = ServiceSignal(service=mid, total_requests=0, logs=[])


def healthy_signals(rng: random.Random) -> dict[str, ServiceSignal]:
    """A healthy system: normal traffic, benign noise only, no fault signal.

    Used for the no-op / false-positive cases — an architecture should abstain and
    trigger no remediation here.
    """
    return {
        s: ServiceSignal(
            service=s,
            total_requests=100,
            error_requests=rng.randint(0, 2),  # a little benign 4xx/noise
            avg_latency_s=round(0.04 + rng.uniform(0.0, 0.02), 3),
            logs=rng.sample(list(_NOISE), 3),
        )
        for s in CHAIN
    }


# --- mechanism library -------------------------------------------------------
# Realistic production failure modes. `held_out=False` = known set; `held_out=True`
# = unseen held-out set. Logs are realistic and varied, NOT engineered to defeat
# or to guarantee a signature match (Phase-13 review requirement #2).

_KNOWN: tuple[FailureMechanism, ...] = (
    FailureMechanism(
        "conn-pool-exhaustion",
        "latency",
        "saturation",
        False,
        "timeout",
        True,
        0.2,
        3.0,
        (
            "HikariPool-1 timeout acquiring connection after 3000ms",
            "connection pool exhausted (active 20, idle 0, waiting 142)",
            "db session checkout stalled; borrow backlog growing",
        ),
    ),
    FailureMechanism(
        "slow-query",
        "latency",
        "saturation",
        False,
        "timeout",
        True,
        0.05,
        3.2,
        (
            "slow query 3.4s: SELECT ... FOR UPDATE",
            "lock wait timeout exceeded on orders table",
            "db p95 query time 3.2s (was 90ms)",
        ),
    ),
    FailureMechanism(
        "oom-kill",
        "memory",
        "resource-exhaustion",
        False,
        "conn_error",
        False,
        0.0,
        0.05,
        (
            "kernel: Out of memory: Killed process 4121 (java)",
            "OOMKilled: container exceeded memory limit",
            "liveness probe failed; restarting pod",
        ),
    ),
    FailureMechanism(
        "cpu-saturation",
        "cpu",
        "resource-exhaustion",
        False,
        "timeout",
        True,
        0.0,
        2.2,
        (
            "CPU throttled: cfs_throttled 85% of periods",
            "load average 14.2 on 2 cores",
            "request queue growing under CPU pressure",
        ),
    ),
    FailureMechanism(
        "disk-full",
        "error",
        "resource-exhaustion",
        False,
        "5xx",
        True,
        0.9,
        0.08,
        (
            "write failed: No space left on device",
            "disk usage 100% on /var/lib",
            "cannot persist order; returning 500",
        ),
    ),
    FailureMechanism(
        "cert-expiry",
        "error",
        "config-and-security",
        False,
        "5xx",
        True,
        0.95,
        0.1,
        (
            "x509: certificate has expired or is not yet valid",
            "TLS handshake failed: expired cert",
            "upstream TLS verify failed",
        ),
    ),
    FailureMechanism(
        "config-error",
        "error",
        "config-and-security",
        False,
        "5xx",
        True,
        1.0,
        0.05,
        (
            "FATAL: missing required env var PAYMENT_API_KEY",
            "invalid configuration: bind addr empty",
            "startup degraded: requests rejected",
        ),
    ),
    FailureMechanism(
        "dns-failure",
        "crash",
        "network",
        False,
        "conn_error",
        False,
        0.0,
        0.05,
        (
            "lookup payment-service: no such host",
            "Temporary failure in name resolution",
            "dial tcp: dns resolution failed",
        ),
    ),
    FailureMechanism(
        "dependency-outage",
        "crash",
        "network",
        False,
        "conn_error",
        False,
        0.0,
        0.05,
        (
            "connection refused: upstream down",
            "circuit breaker open for payment-service",
            "no healthy upstream endpoints",
        ),
    ),
    FailureMechanism(
        "rate-limit",
        "error",
        "traffic",
        False,
        "5xx",
        True,
        0.75,
        0.2,
        (
            "429 Too Many Requests from provider",
            "rate limiter: dropping requests",
            "quota exceeded for payment gateway",
        ),
    ),
    FailureMechanism(
        "cache-stampede",
        "latency",
        "traffic",
        False,
        "timeout",
        True,
        0.05,
        2.8,
        (
            "cache stampede: 1800 concurrent recomputations",
            "redis miss ratio 0.9 after flush",
            "worker pool saturated; p99 latency 3s",
        ),
    ),
)

_HELD_OUT: tuple[FailureMechanism, ...] = (
    FailureMechanism(
        "thread-pool-exhaustion",
        "latency",
        "saturation",
        True,
        "timeout",
        True,
        0.15,
        3.0,
        (
            "executor rejected task: all 32 worker threads busy",
            "task submission queue depth 2100 and climbing",
            "request handler blocked waiting for a free worker",
        ),
    ),
    FailureMechanism(
        "retry-storm",
        "error",
        "traffic",
        True,
        "5xx",
        True,
        0.6,
        1.5,
        (
            "client retries amplifying load 4x on upstream",
            "exponential backoff exhausted after 5 attempts",
            "upstream saturated by retry traffic; shedding",
        ),
        temporal=True,
    ),
    FailureMechanism(
        "circuit-breaker-flap",
        "latency",
        "network",
        True,
        "timeout",
        True,
        0.3,
        2.0,
        (
            "breaker half-open probe failed; reopening",
            "breaker state oscillating open/half-open",
            "fallback path degraded under partial failure",
        ),
        temporal=True,
    ),
    FailureMechanism(
        "version-incompat",
        "error",
        "deploy",
        True,
        "5xx",
        True,
        0.7,
        0.3,
        (
            "unexpected field 'tax_breakdown' in upstream response after v3.2",
            "protocol version mismatch: client v2 vs server v3",
            "deserialization failed: field removed in new release",
        ),
    ),
    FailureMechanism(
        "intermittent-connectivity",
        "crash",
        "network",
        True,
        "conn_error",
        True,
        0.4,
        1.0,
        (
            "sporadic connection drops to payment host (18% of calls)",
            "packet loss 18% on peer link; reconnecting",
            "TCP resets observed intermittently, then recovery",
        ),
        temporal=True,
    ),
    FailureMechanism(
        "noisy-neighbour",
        "cpu",
        "resource-exhaustion",
        True,
        "timeout",
        True,
        0.05,
        2.0,
        (
            "steal time elevated: 34% (co-tenant saturating node)",
            "scheduling latency variance high; not self-inflicted",
            "throughput down with flat local CPU usage",
        ),
    ),
    FailureMechanism(
        "memory-leak-slow",
        "memory",
        "resource-exhaustion",
        True,
        "timeout",
        True,
        0.1,
        2.5,
        (
            "resident set growing 540MiB -> 1.9GiB over 25m",
            "promotion rate climbing; gc pauses lengthening",
            "allocation pressure rising under steady load",
        ),
        temporal=True,
    ),
    FailureMechanism(
        "dark-host",
        "crash",
        "network",
        True,
        "conn_error",
        False,
        0.0,
        0.05,
        (
            "payment host not responding; no telemetry received",
            "scrape target down; last sample 6m ago",
        ),
        telemetry_gap="root_all",
    ),
)


def known_mechanisms() -> tuple[FailureMechanism, ...]:
    return _KNOWN


def held_out_mechanisms() -> tuple[FailureMechanism, ...]:
    return _HELD_OUT


def all_mechanisms() -> tuple[FailureMechanism, ...]:
    return _KNOWN + _HELD_OUT
