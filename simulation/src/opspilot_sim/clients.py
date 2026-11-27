"""Downstream dependency calls with trace propagation and timeouts.

A failure here (timeout, connection error, 5xx) is how a fault in one service
cascades upstream — the raw material for cascading-failure incidents.
"""

from __future__ import annotations

from typing import Any

import httpx

from opspilot_sim.config import Dependency
from opspilot_sim.telemetry import (
    DEP_REQUESTS,
    TRACE_HEADER,
    get_logger,
    get_trace_id,
)

logger = get_logger()


class DependencyError(Exception):
    """A downstream dependency failed (timeout, connection, or 5xx)."""

    def __init__(self, dependency: str, reason: str) -> None:
        super().__init__(f"{dependency}: {reason}")
        self.dependency = dependency
        self.reason = reason


async def call_dependency(
    service: str, dep: Dependency, timeout_s: float
) -> dict[str, Any]:
    """Call one downstream dependency, propagating the trace id.

    Raises :class:`DependencyError` on timeout/connection/5xx so the caller can
    record the cascade and surface an error upstream.
    """
    url = f"{dep.url.rstrip('/')}{dep.path}"
    headers = {TRACE_HEADER: get_trace_id()}
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.post(url, headers=headers, json={})
        if response.status_code >= 500:
            DEP_REQUESTS.labels(service=service, dependency=dep.name, outcome="5xx").inc()
            logger.warning(
                "dependency.error", dependency=dep.name, status=response.status_code
            )
            raise DependencyError(dep.name, f"status {response.status_code}")
        DEP_REQUESTS.labels(service=service, dependency=dep.name, outcome="ok").inc()
        return {"dependency": dep.name, "status": response.status_code}
    except httpx.TimeoutException as exc:
        DEP_REQUESTS.labels(service=service, dependency=dep.name, outcome="timeout").inc()
        logger.warning("dependency.timeout", dependency=dep.name, timeout_s=timeout_s)
        raise DependencyError(dep.name, "timeout") from exc
    except httpx.HTTPError as exc:
        DEP_REQUESTS.labels(service=service, dependency=dep.name, outcome="conn_error").inc()
        logger.warning("dependency.connect_error", dependency=dep.name, error=str(exc))
        raise DependencyError(dep.name, "connection error") from exc
