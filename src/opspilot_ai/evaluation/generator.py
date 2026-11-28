"""Parameterized, reproducible scenario generation (Phase 10).

Hand-authoring ~100 incidents would be error-prone and produce near-duplicates.
Instead we *generate* a large, diverse suite by systematically varying the knobs
that actually change an incident's difficulty — root-cause service, fault type,
severity (relative to the 3s downstream timeout), a distractor signal, and drive
volume. The ground truth is correct **by construction** (we inject exactly the
fault we label), so there is no manual mislabeling and no way to accidentally
leak the answer: the architecture still receives only an anonymized id and a
symptom-only description.

Only faults the simulator makes *observably distinct* are generated:
``latency`` / ``error`` / ``crash``. ``cpu`` / ``memory`` are deliberately
excluded — the current telemetry surfaces them identically to ``latency`` (no
CPU/memory gauge), so labeling them as a distinct fault_type would be unscoreable.
See docs/PHASE_10_EVALUATION.md.
"""

from __future__ import annotations

import random

from opspilot_ai.evaluation.scenarios import DriveSpec, FaultInjection, RootCause, Scenario

# The simulated topology: api-gateway -> order-service -> payment-service.
# A fault's root is one of the two downstream services (the gateway is the entry
# point the symptom is observed at, not where we inject the root cause).
_ROOT_SERVICES = ("order-service", "payment-service")
_ENTRY = "api-gateway"
_ENTRY_PATH = "/checkout"

# order-service's downstream dependency timeout is 3s; a payment latency above it
# cascades (failure trail), below it is "soft" degradation (no failure trail).
_LATENCY_MS = {"soft": 2000, "cascade": 4000}
_ERROR_RATE = {"intermittent": 0.3, "severe": 1.0}


def _fault_params(fault: str, severity: str) -> dict[str, object]:
    if fault == "latency":
        return {"type": "latency", "latency_ms": _LATENCY_MS[severity]}
    if fault == "error":
        return {"type": "error", "error_rate": _ERROR_RATE[severity]}
    return {"type": "crash"}


def _classify(fault: str, severity: str, distractor: bool, root: str) -> str:
    """A human-readable incident class for per-class reporting."""
    if distractor:
        return "competing-hypothesis"
    if fault == "latency" and severity == "soft":
        return "soft-degradation"
    if fault == "latency" and root == "payment-service":
        return "cascade"
    if fault == "error" and severity == "intermittent":
        return "intermittent-error"
    return "single-clear"


def _symptom() -> str:
    return (
        f"Customer-facing requests to {_ENTRY}{_ENTRY_PATH} are failing or "
        f"degraded. Investigate and determine the root cause."
    )


def generate_scenarios(count: int = 100, *, seed: int = 1337) -> list[Scenario]:
    """Return ``count`` reproducible, diverse scenarios (seeded).

    Enumerates the full parameter grid, shuffles deterministically, and takes the
    first ``count`` — so a given (count, seed) always yields the same suite, and a
    larger count is a superset-ish sample of the same space.
    """
    rng = random.Random(seed)
    grid: list[Scenario] = []

    for root in _ROOT_SERVICES:
        for fault in ("latency", "error", "crash"):
            severities = ("soft", "cascade") if fault == "latency" else (
                ("intermittent", "severe") if fault == "error" else ("severe",)
            )
            for severity in severities:
                for distractor in (False, True):
                    for requests in (10, 20):
                        grid.append(_make(root, fault, severity, distractor, requests))

    rng.shuffle(grid)
    # If count exceeds the grid, cycle through it to reach the requested size.
    chosen = grid[:count] if count <= len(grid) else [grid[i % len(grid)] for i in range(count)]
    # Reassign stable sequential ids after selection.
    return [s.model_copy(update={"id": f"gen-{i + 1:04d}"}) for i, s in enumerate(chosen)]


def _make(root: str, fault: str, severity: str, distractor: bool, requests: int) -> Scenario:
    inject = [FaultInjection(service=root, fault=_fault_params(fault, severity))]
    secondary: list[RootCause] = []
    if distractor:
        # A sub-threshold incidental fault on the OTHER downstream service — a red
        # herring that must not be mistaken for the root. It is latent, not the
        # blocking cause, so it is recorded as a secondary (for multi-cause recall)
        # only when it is itself a real (if minor) fault.
        other = next(s for s in _ROOT_SERVICES if s != root)
        inject.append(
            FaultInjection(service=other, fault={"type": "error", "error_rate": 0.1})
        )
        secondary.append(RootCause(service=other, fault_type="error"))
    return Scenario(
        id="gen",  # replaced with a stable sequential id after selection
        difficulty="generated",
        incident_class=_classify(fault, severity, distractor, root),
        title="generated incident",
        symptom=_symptom(),
        inject=inject,
        drive=DriveSpec(target=_ENTRY, path=_ENTRY_PATH, requests=requests),
        expected_root_cause=RootCause(service=root, fault_type=fault),
        expected_root_causes_secondary=secondary,
    )
