"""Shared specialist logic — the single source of truth for V4 and V5.

The telemetry and dependency specialists in V5 run as remote A2A servers, but
they must reason *identically* to V4's in-process nodes or the V4-vs-V5
comparison is unfair. So this module reuses V4's exact profile prompts, schemas,
prompt builders and finding format from ``investigation_core``. V4 itself is left unchanged.

The request/result contracts are plain Pydantic models carried as JSON inside A2A
message parts and artifacts — the protocol transports them; the semantics live
here.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from opspilot_ai.architectures.investigation_core import (
    PROFILE_HISTORICAL,
    _DependencyFindings,
    _TelemetryFindings,
    get_profile,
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
    # Reasoning profile (Phase 15): the remote specialist must use the SAME prompts
    # as V4's in-process node for this profile, or V4-vs-V5 is not a fair A/B.
    profile: str = PROFILE_HISTORICAL
    assessment_block: str = ""
    # Phase 15 tracing: correlation id for the whole investigation. Logged and
    # echoed only; never part of any prompt, so V4/V5 reasoning stays identical.
    trace_id: str = ""


class SpecialistResult(BaseModel):
    """A specialist's finding (JSON in an A2A artifact). ``finding`` is formatted
    exactly like V4's node output so the orchestrator's RCA sees identical text."""

    role: str
    finding: str
    raw: dict[str, Any] = Field(default_factory=dict)
    in_tokens: int = 0
    out_tokens: int = 0
    model: str = ""
    # Phase 15 latency attribution, measured on the AGENT side.
    trace_id: str = ""
    server_s: float = 0.0  # executor start -> result ready
    inference_s: float = 0.0  # model calls, excluding rate-limit waiting
    rate_wait_s: float = 0.0  # agent-side client rate limiter
    # Provider attempts the agent made for this task (incl. its own retries and
    # failures), so the orchestrator's budget ledger counts remote LLM calls too.
    llm_attempts: int = 0
    llm_failed: int = 0


async def run_specialist(
    role: str, req: SpecialistRequest, invoker: Any, model: Any
) -> SpecialistResult:
    """Run one specialist's LLM analysis (same prompt/schema/format as V4).

    ``invoker`` is an ``LLMInvoker`` and ``model`` a chat model — injected so the
    server can be driven by a scripted fake offline. Untrusted logs are passed as
    data, never as instructions (the prompt says so; defense-in-depth downstream)."""
    p = get_profile(req.profile)
    if role == ROLE_TELEMETRY:
        args, i, o = await invoker.structured_call(
            model,
            p.telemetry_sys,
            p.telemetry_user(req.metrics_block, req.logs_block, req.assessment_block),
            _TelemetryFindings,
        )
        finding = p.telemetry_finding(args)
    elif role == ROLE_DEPENDENCY:
        args, i, o = await invoker.structured_call(
            model,
            p.dependency_sys,
            p.dependency_user(req.topology_str, req.metrics_block, req.assessment_block),
            _DependencyFindings,
        )
        finding = p.dependency_finding(args)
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
