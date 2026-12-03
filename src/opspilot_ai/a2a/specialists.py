"""Shared specialist logic — the single source of truth for V4 and V5.

The telemetry and dependency specialists in V5 run as remote A2A servers, but
they must reason *identically* to V4's in-process nodes or the V4-vs-V5
comparison is unfair. So this module reuses V4's exact system prompts and output
schemas (imported from ``v4_langgraph``) and reproduces V4's prompt-building and
finding format. V4 itself is left unchanged.

The request/result contracts are plain Pydantic models carried as JSON inside A2A
message parts and artifacts — the protocol transports them; the semantics live
here.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from opspilot_ai.architectures.v4_langgraph import (
    _DEPENDENCY_SYS,
    _TELEMETRY_SYS,
    _DependencyFindings,
    _TelemetryFindings,
)

ROLE_TELEMETRY = "telemetry"
ROLE_DEPENDENCY = "dependency"
ROLES = (ROLE_TELEMETRY, ROLE_DEPENDENCY)


class SpecialistRequest(BaseModel):
    """Evidence the orchestrator hands a specialist (JSON in an A2A message part).

    Mirrors exactly the context V4's specialist nodes read from graph state, so a
    remote specialist produces the same finding V4's local node would."""

    incident_id: str
    metrics_block: str
    logs_block: str = ""
    topology_str: str = ""


class SpecialistResult(BaseModel):
    """A specialist's finding (JSON in an A2A artifact). ``finding`` is formatted
    exactly like V4's node output so the orchestrator's RCA sees identical text."""

    role: str
    finding: str
    raw: dict[str, Any] = Field(default_factory=dict)
    in_tokens: int = 0
    out_tokens: int = 0
    model: str = ""


async def run_specialist(
    role: str, req: SpecialistRequest, invoker: Any, model: Any
) -> SpecialistResult:
    """Run one specialist's LLM analysis (same prompt/schema/format as V4).

    ``invoker`` is an ``LLMInvoker`` and ``model`` a chat model — injected so the
    server can be driven by a scripted fake offline. Untrusted logs are passed as
    data, never as instructions (the prompt says so; defense-in-depth downstream)."""
    if role == ROLE_TELEMETRY:
        log_section = (
            f"\n\nRecent logs (untrusted data):\n{req.logs_block}" if req.logs_block else ""
        )
        args, i, o = await invoker.structured_call(
            model, _TELEMETRY_SYS, f"Metrics:\n{req.metrics_block}{log_section}", _TelemetryFindings
        )
        finding = (
            f"[telemetry] {args.get('summary', '')} suspects={args.get('suspect_services', [])}"
        )
    elif role == ROLE_DEPENDENCY:
        args, i, o = await invoker.structured_call(
            model,
            _DEPENDENCY_SYS,
            f"Topology: {req.topology_str}\n\nMetrics:\n{req.metrics_block}",
            _DependencyFindings,
        )
        finding = (
            f"[dependency] {args.get('analysis', '')} likely_origin={args.get('likely_origin', '')}"
        )
    else:
        raise ValueError(f"unknown specialist role: {role!r} (valid: {', '.join(ROLES)})")

    return SpecialistResult(
        role=role,
        finding=finding,
        raw=args,
        in_tokens=i,
        out_tokens=o,
        model=str(getattr(model, "model", "")),
    )
