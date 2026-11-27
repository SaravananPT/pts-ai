"""Contract for a remembered incident resolution (long-term memory)."""

from __future__ import annotations

from pydantic import BaseModel


class MemoryRecord(BaseModel):
    """A past incident and how it was resolved — the unit of long-term memory."""

    incident_id: str
    timestamp: str
    diagnosed_service: str | None = None
    diagnosed_fault: str | None = None
    action_type: str | None = None
    action_target: str | None = None
    resolved: bool = False
    detail: str = ""
