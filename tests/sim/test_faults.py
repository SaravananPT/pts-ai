"""Tests for the fault injection engine (no network, no process exit)."""

from __future__ import annotations

import time

import pytest

from opspilot_sim.faults import Fault, FaultInjectedError, FaultStore, FaultType


def test_set_active_clear() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.LATENCY, latency_ms=10))
    assert [f.type for f in store.active()] == [FaultType.LATENCY]
    store.clear(FaultType.LATENCY)
    assert store.active() == []


async def test_error_fault_raises() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.ERROR, error_rate=1.0))
    with pytest.raises(FaultInjectedError):
        await store.apply()


async def test_no_faults_is_noop() -> None:
    store = FaultStore("svc")
    await store.apply()  # must not raise


async def test_latency_fault_delays() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.LATENCY, latency_ms=60))
    start = time.perf_counter()
    await store.apply()
    assert (time.perf_counter() - start) >= 0.05


async def test_memory_fault_retains_allocation() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.MEMORY, memory_mb=1))
    await store.apply()
    await store.apply()
    # Two requests -> two retained 1 MB chunks (a leak).
    assert len(store._leaked) == 2
    store.clear()  # clearing all also frees leaked memory
    assert store._leaked == []


async def test_cpu_fault_consumes_time() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.CPU, cpu_ms=20))
    start = time.perf_counter()
    await store.apply()
    assert (time.perf_counter() - start) >= 0.015


def test_clear_specific_type_leaves_others() -> None:
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.LATENCY, latency_ms=5))
    store.set(Fault(type=FaultType.ERROR, error_rate=0.5))
    store.clear(FaultType.LATENCY)
    assert [f.type for f in store.active()] == [FaultType.ERROR]
