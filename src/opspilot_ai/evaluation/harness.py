"""Drive the live simulation for benchmarking: reset, inject, generate traffic.

Each scenario runs against a freshly restarted stack so metric counters reflect
that incident only (Prometheus counters are cumulative). This module shells out
to ``docker compose`` for restarts and uses HTTP for fault control — it is
benchmark infrastructure, not production code.
"""

from __future__ import annotations

import contextlib
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from opspilot_ai.evaluation.scenarios import Scenario
from opspilot_ai.tools.topology import Topology, default_topology

_COMPOSE_FILE = Path(__file__).resolve().parents[3] / "simulation" / "docker-compose.yml"


class SimHarness:
    """Controls the running simulation for a benchmark run."""

    def __init__(self, topology: Topology | None = None) -> None:
        self._topology = topology or default_topology()
        self._endpoints = self._topology.endpoints()

    def _url(self, service: str, path: str) -> str:
        return f"{self._endpoints[service].rstrip('/')}{path}"

    def restart(self) -> None:
        """Restart all services so metric counters start fresh."""
        subprocess.run(
            ["docker", "compose", "-f", str(_COMPOSE_FILE), "restart"],
            check=True,
            capture_output=True,
        )

    def wait_healthy(self, timeout_s: float = 40.0) -> bool:
        deadline = time.time() + timeout_s
        pending = set(self._endpoints)
        while time.time() < deadline and pending:
            for service in list(pending):
                try:
                    r = httpx.get(self._url(service, "/health"), timeout=2.0)
                    if r.status_code == 200:
                        pending.discard(service)
                except httpx.HTTPError:
                    pass
            if pending:
                time.sleep(1.0)
        return not pending

    def clear_faults(self) -> None:
        for service in self._endpoints:
            with contextlib.suppress(httpx.HTTPError):
                httpx.delete(self._url(service, "/_control/fault"), timeout=5.0)

    def inject(self, scenario: Scenario) -> None:
        for step in scenario.inject:
            httpx.post(
                self._url(step.service, "/_control/fault"), json=step.fault, timeout=5.0
            ).raise_for_status()

    def drive(self, scenario: Scenario) -> None:
        target, path, n = scenario.drive.target, scenario.drive.path, scenario.drive.requests

        def one(_: int) -> None:
            with contextlib.suppress(httpx.HTTPError):
                httpx.post(self._url(target, path), json={}, timeout=15.0)

        with ThreadPoolExecutor(max_workers=min(n, 10)) as pool:
            list(pool.map(one, range(n)))
