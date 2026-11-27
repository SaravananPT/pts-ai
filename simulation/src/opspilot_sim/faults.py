"""Fault injection engine — how incidents are created on demand.

Faults are held in-process and applied at the start of each business request.
They are controlled at runtime via the service's ``/_control/fault`` endpoint so
scenarios can turn an incident on, observe the telemetry, and turn it off.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from enum import StrEnum

from pydantic import BaseModel, Field

from opspilot_sim.telemetry import ACTIVE_FAULTS, get_logger

logger = get_logger()


class FaultType(StrEnum):
    LATENCY = "latency"
    ERROR = "error"
    CPU = "cpu"
    MEMORY = "memory"
    CRASH = "crash"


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


class FaultInjectedError(Exception):
    """Raised when an ``error`` fault fires, so the app returns a 5xx."""


class FaultStore:
    """Holds the active faults for one service and applies them per request."""

    def __init__(self, service_name: str) -> None:
        self._service = service_name
        self._faults: dict[FaultType, Fault] = {}
        # Retained allocations, so the `memory` fault behaves like a real leak.
        self._leaked: list[bytearray] = []

    def set(self, fault: Fault) -> None:
        self._faults[fault.type] = fault
        ACTIVE_FAULTS.labels(service=self._service, fault_type=fault.type.value).set(1)
        logger.warning("fault.injected", fault_type=fault.type.value, params=fault.model_dump())

    def clear(self, fault_type: FaultType | None = None) -> None:
        types = [fault_type] if fault_type else list(self._faults.keys())
        for ft in types:
            self._faults.pop(ft, None)
            ACTIVE_FAULTS.labels(service=self._service, fault_type=ft.value).set(0)
        if fault_type is None:
            self._leaked.clear()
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

        latency = self._faults.get(FaultType.LATENCY)
        if latency and latency.latency_ms > 0:
            await asyncio.sleep(latency.latency_ms / 1000.0)

    @staticmethod
    def _burn_cpu(duration_ms: int) -> None:
        deadline = time.perf_counter() + duration_ms / 1000.0
        x = 0.0
        while time.perf_counter() < deadline:
            x += 1.0  # busy spin
        _ = x
