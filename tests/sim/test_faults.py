"""Tests for the fault injection engine (no network, no process exit)."""

from __future__ import annotations

import asyncio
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


async def test_pool_fault_queues_and_rejects_under_contention() -> None:
    # Behavioural approximation of pool exhaustion: a REAL bounded semaphore. With
    # 2 slots held for 300ms and an 80ms wait budget, concurrent callers beyond the
    # 2 that acquire are genuinely rejected (not a scripted error).
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.POOL, pool_limit=2, pool_work_ms=300, pool_wait_ms=80))

    async def one() -> str:
        try:
            await store.apply()
            return "ok"
        except FaultInjectedError:
            return "rejected"

    results = await asyncio.gather(*[one() for _ in range(8)])
    assert results.count("ok") == 2  # only the pool-limit acquire a slot
    assert results.count("rejected") == 6  # the rest time out waiting
    store.clear()


async def test_pool_fault_no_contention_serves_all() -> None:
    # Sequential requests never contend -> all succeed (real semaphore released).
    store = FaultStore("svc")
    store.set(Fault(type=FaultType.POOL, pool_limit=2, pool_work_ms=5, pool_wait_ms=500))
    for _ in range(4):
        await store.apply()  # must not raise
    store.clear()


async def test_disk_fault_fills_then_enospc_and_cleans_up(tmp_path: object) -> None:
    # Behavioural approximation of disk exhaustion: REAL bytes written to a capped
    # path; once the deterministic budget is exceeded the OS-style ENOSPC fires.
    store = FaultStore("svc")
    store.set(
        Fault(
            type=FaultType.DISK,
            disk_chunk_mb=1,
            disk_budget_mb=3,
            disk_path=str(tmp_path),
        )
    )
    outcomes: list[str] = []
    for _ in range(5):
        try:
            await store.apply()
            outcomes.append("ok")
        except FaultInjectedError:
            outcomes.append("enospc")
    assert outcomes[:2] == ["ok", "ok"]  # first writes succeed
    assert outcomes[2] == "enospc"  # budget (3 MB) exceeded on the 3rd
    store.clear()  # removes the fill file
    assert store._disk_file is None
