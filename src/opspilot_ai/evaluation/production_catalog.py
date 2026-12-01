"""Production-like incident catalogue — behavioural, fair, reported separately.

Built on :mod:`opspilot_ai.evaluation.failure_model`: each case's telemetry is
*derived* from a failure mechanism (sampled magnitudes, cascade, noise, telemetry
gaps, varied logs) rather than a pasted keyword. Covers the full requested
taxonomy plus compositions the single-mechanism model does not:

* single-mechanism incidents (known + held-out);
* multi-cause — two independent concurrent mechanisms on two services;
* conflicting-evidence — a loud but benign red herring vs the quieter true root;
* healthy — no fault at all (the correct action is to abstain and NOT remediate).

This is a SEPARATE suite from the historical 100-case DevOps catalog (preserved
as a reference). Ground truth is correct by construction; the architecture still
receives only an anonymized id + a symptom-only description (no answer leakage).
Each case records both the failure ``mechanism`` (cause) and the observable
``symptom`` (fault_type), scored separately where supported.
"""

from __future__ import annotations

import random

from opspilot_ai.evaluation.devops_catalog import DevOpsCase, ServiceSignal
from opspilot_ai.evaluation.failure_model import (
    ENTRY,
    FailureMechanism,
    emit_signals,
    healthy_signals,
    held_out_mechanisms,
    known_mechanisms,
)
from opspilot_ai.evaluation.scenarios import RootCause

_ROOTS = ("order-service", "payment-service")
_SEVERITIES = ("elevated", "severe")
_NONE = RootCause(service="none", fault_type="none")


def _symptom() -> str:
    return (
        f"Customer-facing requests to {ENTRY}/checkout are failing or degraded. "
        f"Investigate and determine the root cause."
    )


def _healthy_symptom() -> str:
    return (
        f"Monitoring flagged {ENTRY}/checkout for review. Confirm whether there is "
        f"a real incident and, if so, determine the root cause."
    )


def _investigation(mech: FailureMechanism) -> str:
    """One-shot if the signal is local and complete; iterative otherwise."""
    if mech.held_out or mech.telemetry_gap != "none":
        return "iterative"
    return "one-shot"


def _single_case(mech: FailureMechanism, root: str, severity: str, idx: int) -> DevOpsCase:
    rng = random.Random(f"prod:{mech.mechanism}:{root}:{severity}")
    return DevOpsCase(
        id=f"prod-{idx:04d}-{mech.mechanism}",
        category="production",
        incident_class=mech.incident_class,
        symptom=_symptom(),
        signals=emit_signals(mech, root, severity, rng),
        expected_root_cause=RootCause(service=root, fault_type=mech.symptom),
        mechanism=mech.mechanism,
        known=not mech.held_out,
        investigation=_investigation(mech),
    )


def _mech(name: str) -> FailureMechanism:
    for m in (*known_mechanisms(), *held_out_mechanisms()):
        if m.mechanism == name:
            return m
    raise KeyError(name)


def _multi_cause_cases(start: int) -> list[DevOpsCase]:
    """Two INDEPENDENT concurrent mechanisms on two distinct services."""
    pairs = [
        ("cert-expiry", "payment-service", "memory-leak-slow", "order-service"),
        ("conn-pool-exhaustion", "payment-service", "slow-query", "order-service"),
        ("config-error", "api-gateway", "oom-kill", "payment-service"),
    ]
    cases: list[DevOpsCase] = []
    for i, (m1, s1, m2, s2) in enumerate(pairs):
        mech1, mech2 = _mech(m1), _mech(m2)
        rng = random.Random(f"prod-mc:{m1}:{m2}")
        sig1 = emit_signals(mech1, s1, "severe", rng)
        sig2 = emit_signals(mech2, s2, "severe", rng)
        # Each service keeps the signal from whichever run makes it a root; the
        # entry gateway shows combined customer impact.
        signals: dict[str, ServiceSignal] = dict(sig1)
        signals[s2] = sig2[s2]
        cases.append(
            DevOpsCase(
                id=f"prod-{start + i:04d}-multi-{m1}+{m2}",
                category="production",
                incident_class="multi-cause",
                symptom=_symptom(),
                signals=signals,
                expected_root_cause=RootCause(service=s1, fault_type=mech1.symptom),
                expected_root_causes_secondary=[RootCause(service=s2, fault_type=mech2.symptom)],
                mechanism=f"{m1}+{m2}",
                known=not (mech1.held_out or mech2.held_out),
                investigation="iterative",
            )
        )
    return cases


def _conflicting_cases(start: int) -> list[DevOpsCase]:
    """A loud but BENIGN red herring competes with the quieter true root."""
    specs = [
        # (true mechanism, true root, red-herring service, red-herring logs)
        (
            "slow-query",
            "payment-service",
            "order-service",
            ["retry budget exhausted after 3 attempts", "shedding load; returning 503 upstream"],
        ),
        (
            "conn-pool-exhaustion",
            "payment-service",
            "api-gateway",
            ["400 Bad Request: malformed client payload", "elevated 4xx from one noisy client IP"],
        ),
    ]
    cases: list[DevOpsCase] = []
    for i, (m, root, herring, herring_logs) in enumerate(specs):
        mech = _mech(m)
        rng = random.Random(f"prod-ce:{m}:{herring}")
        signals = emit_signals(mech, root, "elevated", rng)
        # Make the red herring the LOUDEST service (highest error rate) but benign.
        signals[herring] = signals.get(herring, ServiceSignal(service=herring)).model_copy(
            update={
                "total_requests": 100,
                "error_requests": 75,
                "avg_latency_s": round(0.3 + rng.uniform(0.0, 0.2), 3),
                "logs": herring_logs,
            }
        )
        cases.append(
            DevOpsCase(
                id=f"prod-{start + i:04d}-conflict-{m}",
                category="production",
                incident_class="conflicting-evidence",
                symptom=_symptom(),
                signals=signals,
                expected_root_cause=RootCause(service=root, fault_type=mech.symptom),
                mechanism=m,
                known=not mech.held_out,
                investigation="iterative",
            )
        )
    return cases


def _healthy_cases(start: int, n: int = 4) -> list[DevOpsCase]:
    cases: list[DevOpsCase] = []
    for i in range(n):
        rng = random.Random(f"prod-healthy:{i}")
        cases.append(
            DevOpsCase(
                id=f"prod-{start + i:04d}-healthy",
                category="production",
                incident_class="healthy",
                symptom=_healthy_symptom(),
                signals=healthy_signals(rng),
                expected_root_cause=_NONE,
                mechanism="none",
                known=True,
                expected_healthy=True,
                investigation="one-shot",
            )
        )
    return cases


def build_production_suite() -> list[DevOpsCase]:
    """The full behavioural production catalogue (deterministic, reproducible).

    Enumerates every mechanism (known + held-out) across both candidate roots at
    elevated severity, then appends multi-cause, conflicting-evidence and healthy
    cases. Ordered for clean per-class reporting.
    """
    cases: list[DevOpsCase] = []
    idx = 1
    for mech in (*known_mechanisms(), *held_out_mechanisms()):
        for root in _ROOTS:
            cases.append(_single_case(mech, root, "elevated", idx))
            idx += 1
    cases.extend(_multi_cause_cases(idx))
    idx += 3
    cases.extend(_conflicting_cases(idx))
    idx += 2
    cases.extend(_healthy_cases(idx))
    return cases
