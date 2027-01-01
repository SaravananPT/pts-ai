"""A 10-service test: branches, shared dependencies and partial failures (January 2027).

The other suites use one straight line of three services. Real systems branch, and
many services share a database or a cache. This suite asks whether the free rules
still find the cause when a failure reaches the gateway by several paths.

Rules are the same as ``heldout_v2``: the cases were committed before anything was
run on them, and nothing is tuned on them. Synthetic data, recorded-style telemetry,
no running services. The AI versions have not been run on it.

    python -m opspilot_ai.evaluation.ten_services [--check]
"""

from __future__ import annotations

import random
from pathlib import Path

from opspilot_ai.evaluation.devops_catalog import DevOpsCase, ServiceSignal
from opspilot_ai.evaluation.failure_model import (
    FailureMechanism,
    held_out_mechanisms,
    known_mechanisms,
)
from opspilot_ai.evaluation.heldout_v2 import NEW_MECHANISMS, ROOT, run_cli
from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.tools.topology import ServiceNode, Topology

DATA_PATH: Path = ROOT / "evaluation_data" / "ten_services" / "cases.jsonl"
REPORT_PATH: Path = ROOT / "benchmarks" / "ten_services_deterministic.json"

# caller -> {dependency: share of the caller's requests that need it}
CALLS: dict[str, dict[str, float]] = {
    "api-gateway": {"auth-service": 0.9, "cart-service": 0.5, "order-service": 0.6},
    "auth-service": {"cache": 0.8, "database": 0.5},
    "cart-service": {"cache": 0.9, "inventory-service": 0.6},
    "order-service": {
        "payment-service": 0.8,
        "inventory-service": 0.7,
        "shipping-service": 0.5,
        "notification-service": 0.3,
    },
    "payment-service": {"database": 0.9},
    "inventory-service": {"database": 0.9},
    "shipping-service": {},
    "notification-service": {},
    "database": {},
    "cache": {},
}
SERVICES = tuple(CALLS)

_SYMPTOM = (
    "Customer-facing requests to api-gateway are failing or degraded. "
    "Investigate and determine the root cause."
)
_REVIEW = (
    "Monitoring flagged api-gateway for review. Confirm whether there is a real "
    "incident and, if so, determine the root cause."
)
_NOISE = (
    "readiness probe ok",
    "GET /health 200 in 2ms",
    "feature flag snapshot refreshed",
    "metrics scrape completed in 11ms",
    "connection to peer re-established after rollout",
)
# One published and one new mechanism per fault type, alternating over the services.
_MECHANISMS = {
    "latency": ("slow-query", "cross-region-routing"),
    "error": ("config-error", "expired-credentials"),
    "cpu": ("cpu-saturation", "crypto-hot-loop"),
    "memory": ("oom-kill", "unbounded-cache"),
    "crash": ("dependency-outage", "failed-startup-migration"),
}


def ten_service_topology() -> Topology:
    return Topology(
        services=[
            ServiceNode(name=n, url=f"http://{n}.invalid", depends_on=list(deps))
            for n, deps in CALLS.items()
        ]
    )


def _mech(name: str) -> FailureMechanism:
    for m in (*known_mechanisms(), *held_out_mechanisms(), *NEW_MECHANISMS):
        if m.mechanism == name:
            return m
    raise KeyError(name)


def _callees_first() -> list[str]:
    """Every service after the services it calls."""
    done: list[str] = []

    def visit(name: str) -> None:
        if name not in done:
            for dep in CALLS[name]:
                visit(dep)
            done.append(name)

    for name in SERVICES:
        visit(name)
    return done


def emit(faults: dict[str, FailureMechanism], rng: random.Random) -> dict[str, ServiceSignal]:
    """Telemetry for all ten services, given the broken ones.

    A failing service breaks the share of each caller's requests that need it, and
    the damage shrinks as it travels up, so the loudest service is often not the cause."""
    signals: dict[str, ServiceSignal] = {}
    broken: dict[str, tuple[float, str]] = {}  # service -> (failed share, how callers see it)
    for name in _callees_first():
        deps: dict[str, dict[str, int]] = {}
        ok = 1.0
        slowest = 0.0
        worst: tuple[float, str] = (0.0, "")
        for dep, share in CALLS[name].items():
            if dep not in broken:
                continue
            failed, outcome = broken[dep]
            hit = min(1.0, share * failed * rng.uniform(0.85, 1.1))
            count = round(hit * 100)
            if count == 0:
                continue
            deps[dep] = {outcome: count}
            ok *= 1.0 - hit
            worst = max(worst, (hit, outcome))
            if outcome == "timeout":
                slowest = max(slowest, 3.0 * hit)
        lost = 1.0 - ok
        logs = rng.sample(list(_NOISE), 2)
        logs += [f"call to {d} failed: {next(iter(o))}" for d, o in deps.items()]
        fault = faults.get(name)
        latency = 0.04 + rng.uniform(0.0, 0.03) + slowest
        reachable = True
        if fault is not None:
            own = min(1.0, fault.base_error_rate * rng.uniform(0.9, 1.1))
            lost = 1.0 - ok * (1.0 - own)
            latency = max(latency, fault.base_latency_s * rng.uniform(0.9, 1.3))
            logs += list(fault.logs[:2])
            reachable = fault.root_reachable
            visible = 1.0 if not reachable else max(own, 0.9 if fault.outcome == "timeout" else 0)
            broken[name] = (visible, fault.outcome)
        elif worst[0] >= 0.03:
            broken[name] = (lost, worst[1])
        signals[name] = ServiceSignal(
            service=name,
            reachable=reachable,
            total_requests=100 if reachable else 0,
            error_requests=(
                round(100 * lost) if reachable and lost > 0.02 else rng.randint(0, 2) * reachable
            ),
            avg_latency_s=round(latency, 3),
            dependency_failures=deps,
            logs=logs,
        )
    return {name: signals[name] for name in SERVICES}


def build_cases() -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []

    def add(family: str, faults: dict[str, str], seed: str, decoy: str | None = None) -> None:
        mechs = {svc: _mech(m) for svc, m in faults.items()}
        signals = emit(mechs, random.Random(f"ten-services:{seed}"))
        if decoy is not None:
            s = signals[decoy]
            signals[decoy] = s.model_copy(
                update={"logs": [*s.logs, "OOMKilled: old event from log archive"]}
            )
        causes = [RootCause(service=s, fault_type=m.symptom) for s, m in mechs.items()]
        cases.append(
            DevOpsCase(
                id=f"ten-{len(cases) + 1:03d}",
                category="ten-services",
                incident_class=family,
                symptom=_SYMPTOM if faults else _REVIEW,
                signals=signals,
                expected_root_cause=(
                    causes[0] if causes else RootCause(service="none", fault_type="none")
                ),
                expected_root_causes_secondary=causes[1:],
                mechanism="+".join(faults.values()),
                known=not any(m in NEW_MECHANISMS for m in mechs.values()),
                expected_healthy=not faults,
                investigation="iterative",
            )
        )

    for i in range(15):  # healthy, five of them with one misleading log line
        add("healthy", {}, f"healthy:{i}", decoy=SERVICES[i] if i < 5 else None)
    for i, name in enumerate(SERVICES):  # every fault type on every service
        for j, options in enumerate(_MECHANISMS.values()):
            mechanism = options[(i + j) % 2]
            shared = name in ("database", "cache", "inventory-service")
            add("shared-dependency" if shared else "single", {name: mechanism}, f"{name}:{j}")
    for a, b in (  # two unrelated failures in different branches
        ("payment-service", "cache"),
        ("shipping-service", "auth-service"),
        ("database", "shipping-service"),
        ("inventory-service", "payment-service"),
        ("cache", "shipping-service"),
    ):
        for m1, m2 in (("config-error", "slow-query"), ("crypto-hot-loop", "dependency-outage")):
            add("two-failures", {a: m1, b: m2}, f"two:{a}:{b}:{m1}")
    return cases


def main() -> int:
    return run_cli("ten_services", DATA_PATH, REPORT_PATH, build_cases(), ten_service_topology())


if __name__ == "__main__":
    raise SystemExit(main())
