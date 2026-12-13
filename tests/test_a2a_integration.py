"""Integration tests over REAL network A2A (in-process uvicorn, mocked LLM).

A specialist server runs on a real 127.0.0.1 port; the orchestrator's A2A client
talks to it over HTTP. No external network, no LLM cost. Covers Agent Card
discovery, successful + concurrent task execution, structured artifacts, auth,
invalid requests, timeouts, remote-down, and the full V5 orchestrator — including
the guarantee that a communication failure never yields a VALIDATED diagnosis.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import uvicorn

from opspilot_ai.a2a.agent_server import build_app
from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.errors import A2AError
from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY, SpecialistRequest
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


# --- fakes -----------------------------------------------------------------
class SpecialistFakeInvoker:
    """Returns scripted structured args by schema; optional delay for timeout tests."""

    def __init__(self, delay: float = 0.0) -> None:
        self._delay = delay

    async def structured_call(
        self, model: Any, system: str, user: str, schema: type[Any]
    ) -> tuple[dict[str, Any], int, int]:
        if self._delay:
            await asyncio.sleep(self._delay)
        name = schema.__name__
        if name == "_TelemetryFindings":
            return (
                {"summary": "payment-service erroring", "suspect_services": ["payment-service"]},
                10,
                4,
            )
        if name == "_DependencyFindings":
            return {"analysis": "order waits on payment", "likely_origin": "payment-service"}, 10, 4
        return {}, 0, 0


class FakeModel:
    model = "fake/model"


class OrchestratorFakeInvoker:
    """Scripts the orchestrator-side RCA + critic calls (by schema)."""

    def __init__(self, valid: bool = True) -> None:
        self._valid = valid

    async def structured_call(
        self, model: Any, system: str, user: str, schema: type[Any]
    ) -> tuple[dict[str, Any], int, int]:
        name = schema.__name__
        if name == "_RootCause":
            return (
                {
                    "root_cause_service": "payment-service",
                    "fault_type": "error",
                    "confidence": 0.8,
                    "rationale": "payment-service 5xx on every call",
                },
                20,
                8,
            )
        if name == "_Critique":
            return {"valid": self._valid, "reason": "evidence supports it"}, 15, 5
        return {}, 0, 0


_METRICS = {
    "api-gateway": ServiceMetrics(service="api-gateway", total_requests=100, error_requests=60),
    "order-service": ServiceMetrics(service="order-service", total_requests=100, error_requests=60),
    "payment-service": ServiceMetrics(
        service="payment-service", total_requests=100, error_requests=100
    ),
}


class FakeTelemetry:
    """payment-service erroring; others healthy."""

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return _METRICS.get(service, ServiceMetrics(service=service))

    async def fetch_logs(self, service: str, limit: int = 40) -> list[dict[str, Any]]:
        if service == "payment-service":
            return [{"message": "returning 500 on every request"}]
        return [{"message": "ok"}]


# --- in-process server helper ---------------------------------------------
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Server:
    def __init__(self, app: Any, port: int) -> None:
        self._srv = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        )
        self.port = port
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._srv.run, daemon=True)
        self._thread.start()
        for _ in range(100):
            with contextlib.suppress(Exception):
                r = httpx.get(f"http://127.0.0.1:{self.port}/.well-known/agent-card.json")
                if r.status_code == 200:
                    return
            time.sleep(0.05)
        raise RuntimeError("A2A server did not start")

    def stop(self) -> None:
        self._srv.should_exit = True
        if self._thread:
            self._thread.join(timeout=5)


@contextlib.contextmanager
def serving(
    role: str,
    *,
    api_key: str | None = None,
    delay: float = 0.0,
    jwt_secret: str | None = None,
    advertise_host: str = "127.0.0.1",
) -> Iterator[str]:
    port = _free_port()
    app = build_app(
        role,
        invoker=SpecialistFakeInvoker(delay=delay),
        model=FakeModel(),
        api_key=api_key,
        jwt_secret=jwt_secret,
        host=advertise_host,
        port=port,
    )
    server = _Server(app, port)
    server.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.stop()


def _req() -> SpecialistRequest:
    return SpecialistRequest(
        incident_id="INC-1",
        metrics_block="- payment-service: error_rate=1.00",
        logs_block="returning 500",
        topology_str="api->[order]",
    )


# --- tests -----------------------------------------------------------------
async def test_card_discovery_and_successful_task() -> None:
    with serving(ROLE_TELEMETRY) as url:
        client = A2ASpecialistClient(url)
        card = await client.discover()
        assert card["name"] == "opspilot-telemetry-specialist"
        assert "analyze_telemetry" in card["skills"]
        result, stats = await client.send(_req(), context_id="ctx-1")
        assert result.finding == "[telemetry] payment-service erroring suspects=['payment-service']"
        assert stats.timeouts == 0 and stats.retries == 0


async def test_concurrent_specialist_requests() -> None:
    with serving(ROLE_TELEMETRY) as t_url, serving(ROLE_DEPENDENCY) as d_url:
        t_client = A2ASpecialistClient(t_url)
        d_client = A2ASpecialistClient(d_url)
        (t_res, _), (d_res, _) = await asyncio.gather(
            t_client.send(_req(), context_id="ctx-1"),
            d_client.send(_req(), context_id="ctx-1"),
        )
        assert t_res.role == ROLE_TELEMETRY
        assert d_res.role == ROLE_DEPENDENCY


async def test_invalid_request_is_typed_failure_not_success() -> None:
    with serving(ROLE_TELEMETRY) as url:
        # Send a message whose text is not a valid SpecialistRequest -> server marks
        # the task FAILED -> client raises, never returns a fabricated result.
        from a2a.client import A2ACardResolver, ClientConfig, create_client
        from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

        async with httpx.AsyncClient(timeout=10) as http:
            card = await A2ACardResolver(http, url).get_agent_card()
            sdk = await create_client(
                card,
                ClientConfig(
                    httpx_client=http, streaming=True, supported_protocol_bindings=["JSONRPC"]
                ),
            )
            msg = Message(role=Role.ROLE_USER, message_id="m1", parts=[Part(text="not json")])
            failed = False
            async for event in sdk.send_message(SendMessageRequest(message=msg)):
                if (
                    event.HasField("task")
                    and event.task.status.state == TaskState.TASK_STATE_FAILED
                ):
                    failed = True
                if event.HasField("status_update") and (
                    event.status_update.status.state == TaskState.TASK_STATE_FAILED
                ):
                    failed = True
            assert failed


async def test_bearer_auth_required_when_key_set() -> None:
    with serving(ROLE_TELEMETRY, api_key="secret") as url:
        # Wrong/no key -> typed A2A error, never a result.
        with pytest.raises(A2AError):
            await A2ASpecialistClient(url, max_retries=0).send(_req(), context_id="c")
        # Correct key -> success.
        ok = A2ASpecialistClient(url, api_key="secret")
        result, _ = await ok.send(_req(), context_id="c")
        assert result.role == ROLE_TELEMETRY


async def test_remote_down_raises_typed_error() -> None:
    client = A2ASpecialistClient(
        f"http://127.0.0.1:{_free_port()}", max_retries=1, retry_base_delay=0.01
    )
    with pytest.raises(A2AError):
        await client.send(_req(), context_id="c")


async def test_timeout_raises_typed_error() -> None:
    with serving(ROLE_TELEMETRY, delay=1.0) as url:
        client = A2ASpecialistClient(url, request_timeout=0.2, max_retries=0)
        with pytest.raises(A2AError):
            await client.send(_req(), context_id="c")


async def test_v5_orchestrator_end_to_end_over_a2a() -> None:
    with serving(ROLE_TELEMETRY) as t_url, serving(ROLE_DEPENDENCY) as d_url:
        from opspilot_ai.architectures.v5_a2a import V5A2ADistributed
        from opspilot_ai.schemas.incident import DiagnosisStatus, Incident

        v5 = V5A2ADistributed(
            FakeModel(),
            FakeTelemetry(),
            default_topology(),
            telemetry_client=A2ASpecialistClient(t_url),
            dependency_client=A2ASpecialistClient(d_url),
            strong_model=FakeModel(),
            invoker=OrchestratorFakeInvoker(valid=True),
        )
        diag = await v5.investigate(Incident(incident_id="INC-1", description="checkout failing"))
        assert diag.architecture == "v5_a2a"
        top = diag.top_hypothesis
        assert top is not None and top.service == "payment-service"
        assert diag.status is DiagnosisStatus.VALIDATED  # critic approved, all specialists up
        assert diag.a2a_calls == 2 and diag.a2a_tasks_completed == 2 and diag.a2a_failures == 0
        assert diag.a2a_overhead_s > 0


async def test_v5_communication_failure_is_never_a_validated_success() -> None:
    # Telemetry specialist is UP; dependency specialist is DOWN (dead port).
    with serving(ROLE_TELEMETRY) as t_url:
        from opspilot_ai.architectures.v5_a2a import V5A2ADistributed
        from opspilot_ai.schemas.incident import DiagnosisStatus, Incident

        v5 = V5A2ADistributed(
            FakeModel(),
            FakeTelemetry(),
            default_topology(),
            telemetry_client=A2ASpecialistClient(t_url),
            dependency_client=A2ASpecialistClient(
                f"http://127.0.0.1:{_free_port()}", max_retries=0
            ),
            strong_model=FakeModel(),
            invoker=OrchestratorFakeInvoker(valid=True),  # even if the critic says valid...
        )
        diag = await v5.investigate(Incident(incident_id="INC-1", description="checkout failing"))
        # ...a remote failure must NOT produce a VALIDATED, actionable diagnosis.
        assert diag.a2a_failures == 1
        assert diag.status is not DiagnosisStatus.VALIDATED
