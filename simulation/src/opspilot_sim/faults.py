"""Fault injection engine — how incidents are created on demand.

Faults are held in-process and applied at the start of each business request.
They are controlled at runtime via the service's ``/_control/fault`` endpoint so
scenarios can turn an incident on, observe the telemetry, and turn it off.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import time
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from opspilot_sim.telemetry import ACTIVE_FAULTS, get_logger

logger = get_logger()


class FaultType(StrEnum):
    LATENCY = "latency"
    ERROR = "error"
    CPU = "cpu"
    MEMORY = "memory"
    CRASH = "crash"
    # Behavioural APPROXIMATIONS (not real infra failures): a bounded semaphore
    # models connection/thread-pool exhaustion, and a real capped file-fill models
    # disk exhaustion. Both EXECUTE (real queueing latency / real bytes + ENOSPC),
    # but they are simulations of the underlying fault, not an actual DB pool or a
    # full production volume. Labeled as such in docs (Phase-13 review #6).
    POOL = "pool"
    DISK = "disk"


class Fault(BaseModel):
    """A single injected fault and its parameters."""

    type: FaultType
    # latency: added delay per request.
    latency_ms: int = 0
    # error: probability [0,1] of returning a 5xx.
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    # cpu: busy-spin duration per request.
    cpu_ms: int = 0
    # memory: MB retained per request (accumulates — a leak).
    memory_mb: int = 0
    # pool (behavioural approximation of connection/thread-pool exhaustion): a real
    # bounded semaphore. Concurrent requests contend for `pool_limit` slots, each
    # held for `pool_work_ms`; a request that cannot acquire a slot within
    # `pool_wait_ms` is rejected (503) — real queueing, real timeouts.
    pool_limit: int = 0
    pool_work_ms: int = 150
    pool_wait_ms: int = 1000
    # disk (behavioural approximation of disk exhaustion): append real bytes to a
    # file under `disk_path` (a small tmpfs in Docker) in `disk_chunk_mb` chunks
    # until the OS raises ENOSPC OR a deterministic `disk_budget_mb` is exceeded
    # (so tests/CI trigger it without depending on the mount size).
    disk_chunk_mb: int = 4
    disk_budget_mb: int = 12
    disk_path: str = "/faultdisk"


class FaultInjectedError(Exception):
    """Raised when an ``error`` fault fires, so the app returns a 5xx."""


class FaultStore:
    """Holds the active faults for one service and applies them per request."""

    def __init__(self, service_name: str) -> None:
        self._service = service_name
        self._faults: dict[FaultType, Fault] = {}
        # Retained allocations, so the `memory` fault behaves like a real leak.
        self._leaked: list[bytearray] = []
        # Real bounded semaphore for the `pool` approximation (created lazily in a
        # running loop); recreated if the configured limit changes.
        self._pool_sem: asyncio.Semaphore | None = None
        self._pool_limit = 0
        # Bytes written so far for the `disk` approximation (deterministic cap),
        # and the file they went to (for cleanup).
        self._disk_written_mb = 0
        self._disk_file: Path | None = None

    def set(self, fault: Fault) -> None:
        self._faults[fault.type] = fault
        ACTIVE_FAULTS.labels(service=self._service, fault_type=fault.type.value).set(1)
        logger.warning("fault.injected", fault_type=fault.type.value, params=fault.model_dump())

    def clear(self, fault_type: FaultType | None = None) -> None:
        types = [fault_type] if fault_type else list(self._faults.keys())
        for ft in types:
            self._faults.pop(ft, None)
            ACTIVE_FAULTS.labels(service=self._service, fault_type=ft.value).set(0)
            if ft is FaultType.POOL:
                self._pool_sem = None
                self._pool_limit = 0
            if ft is FaultType.DISK:
                self._release_disk()
        if fault_type is None:
            self._leaked.clear()
            self._pool_sem = None
            self._pool_limit = 0
            self._release_disk()
        logger.info("fault.cleared", fault_type=fault_type.value if fault_type else "all")

    def active(self) -> list[Fault]:
        return list(self._faults.values())

    async def apply(self) -> None:
        """Apply all active faults to the current request.

        Order matters: a ``crash`` fault terminates the process immediately,
        simulating an application crash under load.
        """
        if FaultType.CRASH in self._faults:
            logger.error("fault.crash", msg="simulated process crash")
            os._exit(1)

        error = self._faults.get(FaultType.ERROR)
        if error and random.random() < error.error_rate:
            raise FaultInjectedError(f"injected error (rate={error.error_rate})")

        cpu = self._faults.get(FaultType.CPU)
        if cpu and cpu.cpu_ms > 0:
            self._burn_cpu(cpu.cpu_ms)

        mem = self._faults.get(FaultType.MEMORY)
        if mem and mem.memory_mb > 0:
            self._leaked.append(bytearray(mem.memory_mb * 1024 * 1024))

        disk = self._faults.get(FaultType.DISK)
        if disk and disk.disk_chunk_mb > 0:
            self._fill_disk(disk)

        pool = self._faults.get(FaultType.POOL)
        if pool and pool.pool_limit > 0:
            await self._contend_pool(pool)

        latency = self._faults.get(FaultType.LATENCY)
        if latency and latency.latency_ms > 0:
            await asyncio.sleep(latency.latency_ms / 1000.0)

    async def _contend_pool(self, pool: Fault) -> None:
        """Real bounded-semaphore queueing (behavioural pool-exhaustion approx).

        Concurrent requests contend for a fixed number of slots; one that cannot
        acquire a slot within the wait budget is rejected — genuine queueing
        latency and genuine timeouts, not a scripted delay."""
        if self._pool_sem is None or self._pool_limit != pool.pool_limit:
            self._pool_sem = asyncio.Semaphore(pool.pool_limit)
            self._pool_limit = pool.pool_limit
        try:
            await asyncio.wait_for(self._pool_sem.acquire(), timeout=pool.pool_wait_ms / 1000.0)
        except TimeoutError:
            logger.warning(
                "pool.exhausted", msg="connection pool exhausted; timeout acquiring connection"
            )
            raise FaultInjectedError(
                "connection pool exhausted; timeout acquiring connection"
            ) from None
        try:
            await asyncio.sleep(pool.pool_work_ms / 1000.0)
        finally:
            self._pool_sem.release()

    def _fill_disk(self, disk: Fault) -> None:
        """Append real bytes to a capped file (behavioural disk-exhaustion approx).

        In Docker the target is a small tmpfs, so the OS eventually raises ENOSPC;
        ``disk_budget_mb`` provides a deterministic cap so tests/CI trigger the same
        failure without depending on the mount size."""
        path = Path(disk.disk_path)
        fill = path / f"{self._service}.fill"
        self._disk_file = fill
        try:
            path.mkdir(parents=True, exist_ok=True)
            with fill.open("ab") as fh:
                fh.write(b"\0" * (disk.disk_chunk_mb * 1024 * 1024))
                fh.flush()
                os.fsync(fh.fileno())
            self._disk_written_mb += disk.disk_chunk_mb
            if self._disk_written_mb >= disk.disk_budget_mb:
                raise OSError(28, "No space left on device")
        except OSError:
            logger.error("disk.full", msg="write failed: No space left on device")
            raise FaultInjectedError("write failed: No space left on device") from None

    def _release_disk(self) -> None:
        if self._disk_file is not None:
            with contextlib.suppress(OSError):
                self._disk_file.unlink(missing_ok=True)
        self._disk_file = None
        self._disk_written_mb = 0

    @staticmethod
    def _burn_cpu(duration_ms: int) -> None:
        deadline = time.perf_counter() + duration_ms / 1000.0
        x = 0.0
        while time.perf_counter() < deadline:
            x += 1.0  # busy spin
        _ = x
