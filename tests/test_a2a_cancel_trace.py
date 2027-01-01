"""Phase 15: A2A cancellation propagation, latency attribution and tracing.

Real uvicorn servers on real 127.0.0.1 ports; the model is a scripted fake, so
these run offline at zero cost. The cancellation tests check the AGENT side:
the in-flight model call must actually be cancelled, not just abandoned by the
client (an abandoned call keeps spending model quota)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from opspilot_ai.a2a.agent_server import build_app
from opspilot_ai.a2a.auth import audience_for
from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.errors import A2ATimeoutError
from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY
from opspilot_ai.architectures.langchain_model import LLM_RATE_WAIT
from opspilot_ai.tools.topology import default_topology
from test_a2a_integration import (
    FakeModel,
    FakeTelemetry,
    OrchestratorFakeInvoker,
    SpecialistFakeInvoker,
    _free_port,
    _req,
    _Server,
)

SECRET = "x" * 40


class _Recording(SpecialistFakeInvoker):
    """Fake model call that records whether it started, finished or was cancelled
    (thread-safe Events, because the server runs in another thread)."""

    def __init__(self, delay: float, rate_wait: float = 0.0) -> None:
        super().__init__(delay=delay)
        self.rate_wait = rate_wait
        self.started = threading.Event()
        self.finished = threading.Event()
        self.cancelled = threading.Event()

    async def structured_call(
        self, model: Any, system: str, user: str, schema: type[Any]
    ) -> tuple[dict[str, Any], int, int]:
        self.started.set()
        cell = LLM_RATE_WAIT.get()
        if self.rate_wait and cell is not None:  # simulate limiter waiting
            await asyncio.sleep(self.rate_wait)
            cell[0] += self.rate_wait
        try:
            out = await super().structured_call(model, system, user, schema)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        self.finished.set()
        return out


@contextlib.contextmanager
def _serve(role: str, invoker: Any, jwt: bool = False) -> Iterator[str]:
    port = _free_port()
    app = build_app(
        role,
        invoker=invoker,
        model=FakeModel(),
        jwt_secret=SECRET if jwt else None,
        host="127.0.0.1",
        port=port,
    )
    srv = _Server(app, port)
    srv.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.stop()


def _client(url: str, role: str, timeout: float, jwt: bool = False) -> A2ASpecialistClient:
    kw: dict[str, Any] = {"request_timeout": timeout, "max_retries": 0}
    if jwt:
        kw |= {
            "jwt_secret": SECRET,
            "expected_identity": audience_for(role),
            "skill": "analyze_telemetry",
        }
    return A2ASpecialistClient(url, **kw)


@pytest.mark.parametrize("jwt", [False, True])
async def test_timeout_cancels_the_remote_model_call(jwt: bool) -> None:
    inv = _Recording(delay=5.0)
    with _serve(ROLE_TELEMETRY, inv, jwt=jwt) as url:
        client = _client(url, ROLE_TELEMETRY, timeout=0.8, jwt=jwt)
        t0 = time.perf_counter()
        with pytest.raises(A2ATimeoutError) as ei:
            await client.send(_req(), context_id="c1")
        assert time.perf_counter() - t0 < 3.5  # bounded: timeout + ≤2 s cancel
        stats = ei.value.stats
        assert stats is not None and stats.cancel_sent is True  # type: ignore[attr-defined]
        # Agent side: the model call was really cancelled, and never completed.
        assert inv.cancelled.wait(3.0)
        assert not inv.finished.is_set()


async def test_upstream_cancellation_propagates_to_the_agent() -> None:
    inv = _Recording(delay=5.0)
    with _serve(ROLE_TELEMETRY, inv) as url:
        client = _client(url, ROLE_TELEMETRY, timeout=30)
        task = asyncio.create_task(client.send(_req(), context_id="c2"))
        assert await asyncio.to_thread(inv.started.wait, 3.0)
        task.cancel()  # e.g. the whole investigation was cancelled
        with pytest.raises(asyncio.CancelledError):
            await task
        assert inv.cancelled.wait(3.0) and not inv.finished.is_set()


async def test_completed_task_is_unaffected_and_timings_are_attributed() -> None:
    inv = _Recording(delay=0.30, rate_wait=0.20)
    with _serve(ROLE_TELEMETRY, inv) as url:
        req = _req().model_copy(update={"trace_id": "trace-abc"})
        result, stats = await _client(url, ROLE_TELEMETRY, timeout=10).send(req, context_id="c3")
    assert result.trace_id == "trace-abc"  # correlation id crossed the wire
    assert not stats.cancel_sent
    assert 0.18 <= result.rate_wait_s <= 0.35  # quota waiting, separated...
    assert 0.28 <= result.inference_s <= 0.6  # ...from model time
    assert result.server_s >= result.inference_s + result.rate_wait_s
    assert stats.last_rpc_s >= result.server_s  # transport = rpc - server >= 0
    assert stats.latency_s >= stats.discovery_s + stats.setup_s + stats.rpc_s - 1e-3


async def test_v5_diagnosis_carries_spans_and_wall_time() -> None:
    from opspilot_ai.architectures.v5_a2a import V5A2ADistributed
    from opspilot_ai.schemas.incident import Incident

    t_inv, d_inv = _Recording(delay=0.4), _Recording(delay=0.4)
    with _serve(ROLE_TELEMETRY, t_inv) as t_url, _serve(ROLE_DEPENDENCY, d_inv) as d_url:
        v5 = V5A2ADistributed(
            FakeModel(),
            FakeTelemetry(),
            default_topology(),
            telemetry_client=A2ASpecialistClient(t_url),
            dependency_client=A2ASpecialistClient(d_url),
            strong_model=FakeModel(),
            invoker=OrchestratorFakeInvoker(valid=True),
        )
        diag = await v5.investigate(Incident(incident_id="INC-9", description="checkout"))
    t = diag.a2a_timing
    assert {s["trace_id"] for s in diag.spans} == {"inc-INC-9"}
    assert {s["agent"] for s in diag.spans} == {ROLE_TELEMETRY, ROLE_DEPENDENCY}
    # Parallel delegations: wall time is well below the summed round trips, which
    # is why the legacy summed a2a_overhead_s overstates the cost.
    assert t["wall_s"] < 0.8 * t["round_trip_s"]
    assert t["agent_inference_s"] >= 0.75
    assert t["transport_s"] < t["agent_inference_s"]
    assert diag.a2a_overhead_s == pytest.approx(t["round_trip_s"], abs=1e-3)
