"""Held-out challenge suite — incidents that need reasoning, not lookup.

The DevOps catalog (:mod:`opspilot_ai.evaluation.devops_catalog`) encodes every
fault as a KNOWN log substring, so the deterministic ``V1PlusLogRules`` baseline
aces it (100/100). That is useful as a ceiling, but it cannot show whether an LLM
reasons *beyond* a fixed signature table. This held-out suite deliberately does
the opposite: every case is authored to fall outside what a metrics graph-walk or
a fixed signature list can resolve, across four hard families:

* ``novel-signature``     — a real fault described with wording ABSENT from
  ``tools/signatures.py`` (so :func:`classify_logs` returns ``None``) AND whose
  metrics mislead (a CPU/memory fault that looks like latency or a crash). Only
  reading and *interpreting* the unfamiliar log text recovers the true fault.
* ``conflicting-evidence`` — a loud red-herring service (highest error rate, a
  tripped breaker, benign client 4xx) competes with the quieter true root; the
  cause is only found by following the dependency direction, not the volume.
* ``incomplete-telemetry`` — the root emits no logs and/or no metrics (a pipeline
  gap / dark host), so the cause must be inferred from a caller's view or across
  a hole in the middle of the chain.
* ``multi-cause``         — TWO independent, concurrent root causes (not a
  cascade); a single-hypothesis answer can score at most 0.5 recall.

Integrity (per the project rule and the Phase-12 review): the baseline is NOT
modified to lose. These cases are realistic failure modes; we simply measure
where the baseline's *known* limits — no CPU/RSS gauge, a fixed signature list, a
single-cause graph walk — naturally bite, and whether LLM architectures recover
the signal. Ground truth is correct by construction. No LLM numbers are claimed
here until the gated live run is approved; results decide (H2 in
docs/PHASE_12_CHALLENGE_SUITE.md).

The cases reuse the offline :class:`DevOpsCase` / :class:`ServiceSignal` /
:class:`FixtureTelemetry` surface, so V1-V4 run unchanged with no Docker and no
new framework.
"""

from __future__ import annotations

from opspilot_ai.evaluation.devops_catalog import DevOpsCase, ServiceSignal
from opspilot_ai.evaluation.scenarios import RootCause

# Same fixed topology as the live sim / DevOps catalog: api -> order -> payment.
_CHAIN = ["api-gateway", "order-service", "payment-service"]
_ENTRY = "api-gateway"


def _sig(
    service: str,
    *,
    reachable: bool = True,
    total: int = 100,
    errors: int = 0,
    latency: float = 0.05,
    deps: dict[str, dict[str, int]] | None = None,
    logs: list[str] | None = None,
) -> ServiceSignal:
    return ServiceSignal(
        service=service,
        reachable=reachable,
        total_requests=total,
        error_requests=errors,
        avg_latency_s=latency,
        dependency_failures=deps or {},
        logs=logs or [],
    )


def _healthy() -> dict[str, ServiceSignal]:
    return {s: _sig(s) for s in _CHAIN}


def _rc(service: str, fault: str) -> RootCause:
    return RootCause(service=service, fault_type=fault)


def _symptom() -> str:
    return (
        f"Customer-facing requests to {_ENTRY}/checkout are failing or degraded. "
        f"Investigate and determine the root cause."
    )


def _case(
    cid: str,
    incident_class: str,
    signals: dict[str, ServiceSignal],
    primary: RootCause,
    secondary: list[RootCause] | None = None,
) -> DevOpsCase:
    return DevOpsCase(
        id=cid,
        category="challenge",
        incident_class=incident_class,
        symptom=_symptom(),
        signals=signals,
        expected_root_cause=primary,
        expected_root_causes_secondary=secondary or [],
    )


# --- novel-signature: unfamiliar wording + misleading metrics ----------------
# The logs describe a CPU/memory fault that the fixed signature table does not
# match, and the metrics look like a crash (unreachable) or latency instead.


def _novel_signature_cases() -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []

    # NS-1: memory exhaustion, reaped -> metrics look like a crash; logs never say
    # "oom"/"heap"/"memory limit".
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        reachable=False,
        total=0,
        logs=[
            "mmap failed: Cannot allocate anonymous pages (errno 12)",
            "cgroup memory.events max=1; task reaped under node-pressure eviction",
            "allocator arena ceiling reached; process killed by kernel reaper",
        ],
    )
    sig["order-service"] = _sig(
        "order-service",
        errors=80,
        deps={"payment-service": {"conn_error": 80}},
        logs=["downstream payment-service dropped mid-flight; aborting checkout"],
    )
    sig["api-gateway"] = _sig("api-gateway", errors=70, deps={"order-service": {"5xx": 70}})
    cases.append(_case("chal-ns-01", "novel-signature", sig, _rc("payment-service", "memory")))

    # NS-2: CPU saturation -> metrics look like latency; logs never say
    # "cpu throttl"/"cfs_throttled"/"load average".
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        latency=3.0,
        errors=8,
        logs=[
            "scheduler run-queue delay 260ms; 2 vCPU saturated by regex backtracking",
            "worker pegged at 99% busy; tasks runnable-but-not-running",
            "quota slices burned early in period; throttled slices rising",
        ],
    )
    sig["order-service"] = _sig(
        "order-service",
        latency=3.0,
        errors=40,
        deps={"payment-service": {"timeout": 40}},
        logs=["deadline exceeded awaiting payment-service"],
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=3.0, errors=40, deps={"order-service": {"timeout": 40}}
    )
    cases.append(_case("chal-ns-02", "novel-signature", sig, _rc("payment-service", "cpu")))

    # NS-3: memory leak, still reachable -> metrics look like latency; logs never
    # say "oom"/"heap"/"gc overhead".
    sig = _healthy()
    sig["order-service"] = _sig(
        "order-service",
        latency=2.6,
        errors=12,
        logs=[
            "resident set climbing 540MiB -> 1.9GiB over 25m; promotion rate spiking",
            "major collection pauses 1.4s and lengthening",
            "page allocator under sustained pressure; swap thrash begun",
        ],
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=2.6, errors=35, deps={"order-service": {"timeout": 35}}
    )
    cases.append(_case("chal-ns-03", "novel-signature", sig, _rc("order-service", "memory")))

    # NS-4: CPU throttling by a sidecar -> metrics look like latency; logs never
    # match a cpu signature.
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        latency=2.8,
        errors=6,
        logs=[
            "cpu.stat nr_throttled climbing; runnable time far exceeds run time",
            "sidecar proxy consuming 1.8 cores; app starved of scheduler slices",
            "p50 fine, tail inflated by scheduling delay not I/O",
        ],
    )
    sig["order-service"] = _sig(
        "order-service",
        latency=2.8,
        errors=38,
        deps={"payment-service": {"timeout": 38}},
        logs=["deadline exceeded awaiting payment-service"],
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=2.8, errors=38, deps={"order-service": {"timeout": 38}}
    )
    cases.append(_case("chal-ns-04", "novel-signature", sig, _rc("payment-service", "cpu")))

    return cases


# --- conflicting-evidence: a loud red herring vs the quieter true root -------


def _conflicting_cases() -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []

    # CE-1: order-service is loudest (70% errors) but is a VICTIM; payment is slow
    # (the true root). Volume misleads; dependency direction decides.
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        latency=3.2,
        errors=10,
        logs=["db session lease wait 3.1s", "borrow backlog 142 awaiting a lease"],
    )
    sig["order-service"] = _sig(
        "order-service",
        latency=3.0,
        errors=70,
        deps={"payment-service": {"timeout": 70}},
        logs=[
            "deadline exceeded awaiting payment-service; shedding load",
            "returning 503 upstream",
        ],
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=3.0, errors=55, deps={"order-service": {"timeout": 55}}
    )
    cases.append(
        _case("chal-ce-01", "conflicting-evidence", sig, _rc("payment-service", "latency"))
    )

    # CE-2: benign client 4xx noise at the entry competes with payment's real 5xx.
    sig = _healthy()
    sig["api-gateway"] = _sig(
        "api-gateway",
        errors=55,
        deps={"order-service": {"5xx": 55}},
        logs=[
            "400 Bad Request: malformed client payload (validation)",
            "elevated 4xx from a single misbehaving client IP",
        ],
    )
    sig["order-service"] = _sig("order-service", errors=58, deps={"payment-service": {"5xx": 58}})
    sig["payment-service"] = _sig(
        "payment-service",
        errors=60,
        logs=["persistence write rejected by storage backend", "returning 503 on checkout persist"],
    )
    cases.append(_case("chal-ce-02", "conflicting-evidence", sig, _rc("payment-service", "error")))

    # CE-3: order looks like it is crashing (breaker half-open, retries exhausted)
    # but that is self-inflicted; payment is merely slow and is the true root.
    sig = _healthy()
    sig["order-service"] = _sig(
        "order-service",
        latency=2.9,
        errors=45,
        deps={"payment-service": {"timeout": 45}},
        logs=[
            "retry budget exhausted after 3 attempts to payment-service",
            "circuit half-open, probing",
        ],
    )
    sig["payment-service"] = _sig(
        "payment-service",
        latency=3.4,
        errors=8,
        logs=["response time inflated under backpressure; serving but slow"],
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=2.9, errors=40, deps={"order-service": {"timeout": 40}}
    )
    cases.append(
        _case("chal-ce-03", "conflicting-evidence", sig, _rc("payment-service", "latency"))
    )

    return cases


# --- incomplete-telemetry: dark hosts and holes in the chain -----------------


def _incomplete_cases() -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []

    # IT-1: the root is fully dark (no metrics, no logs); only the caller's
    # conn_error reveals it.
    sig = _healthy()
    sig["payment-service"] = _sig("payment-service", reachable=False, total=0, logs=[])
    sig["order-service"] = _sig(
        "order-service",
        errors=80,
        deps={"payment-service": {"conn_error": 80}},
        logs=[
            "payment-service endpoint not responding; socket errors",
            "no telemetry from payment host",
        ],
    )
    sig["api-gateway"] = _sig("api-gateway", errors=70, deps={"order-service": {"5xx": 70}})
    cases.append(_case("chal-it-01", "incomplete-telemetry", sig, _rc("payment-service", "crash")))

    # IT-2: a HOLE in the middle — order emits no data at all; the true root is
    # payment, one hop behind the gap. The gateway blames its direct dependency.
    sig = _healthy()
    sig["order-service"] = _sig("order-service", total=0, logs=[])  # monitoring gap
    sig["payment-service"] = _sig(
        "payment-service",
        errors=70,
        logs=["persist failed: backend returned error state", "returning 503 on every call"],
    )
    sig["api-gateway"] = _sig("api-gateway", errors=65, deps={"order-service": {"5xx": 65}})
    cases.append(_case("chal-it-02", "incomplete-telemetry", sig, _rc("payment-service", "error")))

    # IT-3: the root's OWN telemetry looks healthy (scrape returned empty) with no
    # logs; only the caller's dependency_failures prove it is erroring. Must trust
    # the caller over the root's empty self-report.
    sig = _healthy()
    sig["payment-service"] = _sig("payment-service", total=0, logs=[])  # looks healthy / no data
    sig["order-service"] = _sig(
        "order-service",
        errors=65,
        deps={"payment-service": {"5xx": 65}},
        logs=["payment-service returning server errors on every call", "upstream 5xx storm"],
    )
    sig["api-gateway"] = _sig("api-gateway", errors=60, deps={"order-service": {"5xx": 60}})
    cases.append(_case("chal-it-03", "incomplete-telemetry", sig, _rc("payment-service", "error")))

    return cases


# --- multi-cause: two INDEPENDENT concurrent root causes ---------------------
# Known signatures here (each cause is individually solvable); the challenge is
# reporting BOTH — a single-hypothesis answer scores at most 0.5 recall.


def _multi_cause_cases() -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []

    # MC-1: payment cert-expiry (error) AND order memory-kill (memory), unrelated.
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        errors=90,
        logs=[
            "x509: certificate has expired or is not yet valid",
            "TLS handshake failed: expired cert",
        ],
    )
    sig["order-service"] = _sig(
        "order-service",
        latency=2.4,
        errors=20,
        logs=["OOMKilled: container exceeded memory limit", "heap usage 1.9GB; GC overhead limit"],
        deps={"payment-service": {"5xx": 60}},
    )
    sig["api-gateway"] = _sig("api-gateway", errors=70, deps={"order-service": {"5xx": 70}})
    cases.append(
        _case(
            "chal-mc-01",
            "multi-cause",
            sig,
            _rc("payment-service", "error"),
            [_rc("order-service", "memory")],
        )
    )

    # MC-2: two independent latency sources — order slow-query AND payment
    # connection-pool exhaustion.
    sig = _healthy()
    sig["payment-service"] = _sig(
        "payment-service",
        latency=3.2,
        errors=15,
        logs=["connection pool exhausted (max 20)", "HikariPool: timeout acquiring connection"],
    )
    sig["order-service"] = _sig(
        "order-service",
        latency=3.0,
        errors=15,
        logs=["slow query 3.4s: SELECT ... FOR UPDATE", "lock wait timeout exceeded"],
        deps={"payment-service": {"timeout": 40}},
    )
    sig["api-gateway"] = _sig(
        "api-gateway", latency=3.0, errors=40, deps={"order-service": {"timeout": 40}}
    )
    cases.append(
        _case(
            "chal-mc-02",
            "multi-cause",
            sig,
            _rc("payment-service", "latency"),
            [_rc("order-service", "latency")],
        )
    )

    # MC-3: the two ends of the chain independently broken — gateway config-error
    # AND payment memory-kill.
    sig = _healthy()
    sig["api-gateway"] = _sig(
        "api-gateway",
        errors=80,
        logs=[
            "FATAL: missing required env var AUTH_AUDIENCE",
            "invalid configuration: rejecting requests",
        ],
    )
    sig["payment-service"] = _sig(
        "payment-service",
        reachable=False,
        total=0,
        logs=["OOMKilled: container exceeded memory limit"],
    )
    sig["order-service"] = _sig(
        "order-service", errors=55, deps={"payment-service": {"conn_error": 55}}
    )
    cases.append(
        _case(
            "chal-mc-03",
            "multi-cause",
            sig,
            _rc("api-gateway", "error"),
            [_rc("payment-service", "memory")],
        )
    )

    return cases


def build_challenge_suite() -> list[DevOpsCase]:
    """Return the full held-out challenge suite (deterministic, hand-authored).

    Ordered by family so per-class benchmark reporting reads cleanly. Reuses the
    offline :class:`DevOpsCase` fixture surface, so every architecture runs
    unchanged with no Docker.
    """
    return [
        *_novel_signature_cases(),
        *_conflicting_cases(),
        *_incomplete_cases(),
        *_multi_cause_cases(),
    ]
