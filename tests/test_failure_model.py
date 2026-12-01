"""Invariants for the behavioural failure-signal model (offline, no network)."""

from __future__ import annotations

import random

from opspilot_ai.evaluation.failure_model import (
    CHAIN,
    all_mechanisms,
    emit_signals,
    healthy_signals,
    held_out_mechanisms,
    known_mechanisms,
)

_CLASSIFIABLE = {"latency", "error", "cpu", "memory", "crash"}


def _dump(signals: dict[str, object]) -> dict[str, object]:
    return {k: v.model_dump() for k, v in signals.items()}  # type: ignore[attr-defined]


def test_emit_is_deterministic_for_a_seed() -> None:
    mech = known_mechanisms()[0]
    a = emit_signals(mech, "payment-service", "elevated", random.Random(7))
    b = emit_signals(mech, "payment-service", "elevated", random.Random(7))
    assert _dump(a) == _dump(b)


def test_emit_varies_across_seeds() -> None:
    # Different seeds should produce different wording/magnitudes at least once —
    # the model is not a single fixed keyword dump.
    mech = known_mechanisms()[0]
    variants = {
        tuple(
            emit_signals(mech, "payment-service", "elevated", random.Random(s))[
                "payment-service"
            ].logs
        )
        for s in range(8)
    }
    assert len(variants) > 1


def test_root_signal_reflects_mechanism() -> None:
    for mech in all_mechanisms():
        sig = emit_signals(mech, "payment-service", "severe", random.Random(1))
        root = sig["payment-service"]
        assert root.reachable == mech.root_reachable
        if mech.base_error_rate > 0 and mech.root_reachable:
            assert root.error_requests > 0
        if mech.base_latency_s > 1.0 and mech.root_reachable:
            assert root.avg_latency_s > 1.0


def test_symptom_is_classifiable_and_distinct_from_mechanism() -> None:
    # Mechanism (cause) and symptom (fault_type) are separate; many mechanisms
    # share a symptom (e.g. conn-pool and slow-query both present as latency).
    by_symptom: dict[str, set[str]] = {}
    for mech in all_mechanisms():
        assert mech.symptom in _CLASSIFIABLE
        by_symptom.setdefault(mech.symptom, set()).add(mech.mechanism)
    assert any(len(v) > 1 for v in by_symptom.values())


def test_telemetry_gap_blanks_the_root() -> None:
    gapped = [m for m in all_mechanisms() if m.telemetry_gap == "root_all"]
    assert gapped, "expected at least one dark-host mechanism"
    sig = emit_signals(gapped[0], "payment-service", "elevated", random.Random(3))
    root = sig["payment-service"]
    assert root.logs == [] and root.total_requests == 0


def test_every_service_has_noise_unless_gapped() -> None:
    mech = known_mechanisms()[0]  # conn-pool, no gap
    sig = emit_signals(mech, "payment-service", "elevated", random.Random(9))
    for svc in CHAIN:
        assert sig[svc].logs, f"{svc} should carry at least a noise line"


def test_healthy_signals_are_benign() -> None:
    sig = healthy_signals(random.Random(2))
    for svc in CHAIN:
        s = sig[svc]
        assert s.reachable
        assert s.error_requests <= 2
        assert s.avg_latency_s < 0.1
        assert s.logs  # benign noise only


def test_known_and_held_out_are_disjoint_and_flagged() -> None:
    known = {m.mechanism for m in known_mechanisms()}
    held = {m.mechanism for m in held_out_mechanisms()}
    assert known.isdisjoint(held)
    assert all(not m.held_out for m in known_mechanisms())
    assert all(m.held_out for m in held_out_mechanisms())
