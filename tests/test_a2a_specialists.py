"""Unit tests for the shared A2A specialist logic (no network, mocked LLM)."""

from __future__ import annotations

from typing import Any

import pytest

from opspilot_ai.a2a.specialists import (
    ROLE_DEPENDENCY,
    ROLE_TELEMETRY,
    SpecialistRequest,
    SpecialistResult,
    run_specialist,
)


class FakeInvoker:
    """Records the (system, schema) it was called with; returns scripted args."""

    def __init__(self, args: dict[str, Any]) -> None:
        self._args = args
        self.calls: list[tuple[str, Any]] = []

    async def structured_call(
        self, model: Any, system: str, user: str, schema: type[Any]
    ) -> tuple[dict[str, Any], int, int]:
        self.calls.append((system, schema))
        return self._args, 11, 7


class FakeModel:
    model = "fake/model"


def _req() -> SpecialistRequest:
    return SpecialistRequest(
        incident_id="INC-1",
        metrics_block="- payment-service: error_rate=1.00",
        logs_block="returning 500",
        topology_str="api->[order]; order->[payment]",
    )


async def test_telemetry_specialist_uses_v4_prompt_and_format() -> None:
    from opspilot_ai.architectures.v4_langgraph import _TELEMETRY_SYS, _TelemetryFindings

    inv = FakeInvoker({"summary": "payment erroring", "suspect_services": ["payment-service"]})
    res = await run_specialist(ROLE_TELEMETRY, _req(), inv, FakeModel())

    # Same prompt + schema as V4 -> fair comparison.
    assert inv.calls == [(_TELEMETRY_SYS, _TelemetryFindings)]
    # Same finding format as V4's node output.
    assert res.finding == "[telemetry] payment erroring suspects=['payment-service']"
    assert res.role == ROLE_TELEMETRY
    assert (res.in_tokens, res.out_tokens) == (11, 7)


async def test_dependency_specialist_uses_v4_prompt_and_format() -> None:
    from opspilot_ai.architectures.v4_langgraph import _DEPENDENCY_SYS, _DependencyFindings

    inv = FakeInvoker({"analysis": "order waits on payment", "likely_origin": "payment-service"})
    res = await run_specialist(ROLE_DEPENDENCY, _req(), inv, FakeModel())

    assert inv.calls == [(_DEPENDENCY_SYS, _DependencyFindings)]
    assert res.finding == "[dependency] order waits on payment likely_origin=payment-service"


async def test_unknown_role_raises() -> None:
    with pytest.raises(ValueError, match="unknown specialist role"):
        await run_specialist("bogus", _req(), FakeInvoker({}), FakeModel())


def test_request_result_json_roundtrip() -> None:
    # The contracts travel as JSON inside A2A message parts / artifacts.
    req = _req()
    assert SpecialistRequest.model_validate_json(req.model_dump_json()) == req
    res = SpecialistResult(role="telemetry", finding="[telemetry] x suspects=[]", raw={"a": 1})
    assert SpecialistResult.model_validate_json(res.model_dump_json()) == res
