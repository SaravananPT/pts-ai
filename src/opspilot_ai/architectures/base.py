"""Common interface every execution architecture implements.

A fair benchmark requires an identical contract: each architecture takes an
:class:`Incident` and returns a :class:`Diagnosis`. How it gets there — plain
Python, one agent, or a graph of agents — is what we are measuring.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Protocol

from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.tools.telemetry import ServiceMetrics


class TelemetrySource(Protocol):
    """The telemetry capability an architecture depends on (DI seam for tests)."""

    async def fetch_metrics(self, service: str) -> ServiceMetrics: ...


class Architecture(ABC):
    """Base class for V1..V4."""

    #: Stable identifier used in diagnoses and benchmark reports.
    name: str = "architecture"

    @abstractmethod
    async def investigate(self, incident: Incident) -> Diagnosis:
        """Investigate the incident and return a diagnosis."""
