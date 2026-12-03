"""A2A client used by the V5 orchestrator to delegate to remote specialists.

Wraps the official SDK client with production concerns: Agent Card discovery,
per-request connect/read timeouts, bounded exponential-backoff retry on
*transport* failures only (never on a genuine task failure), bearer auth, and
typed errors so a communication failure can never masquerade as a successful
(empty) diagnosis. Returns the specialist's structured findings plus per-call
stats (latency, retries, timeouts) for benchmarking A2A overhead.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_artifact_text
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

from opspilot_ai.a2a.errors import A2AProtocolError, A2ATimeoutError, A2AUnavailableError
from opspilot_ai.a2a.specialists import SpecialistRequest, SpecialistResult

logger = logging.getLogger("opspilot_ai.a2a.client")

# Transport-level failures worth retrying (a FAILED *task* is NOT retried).
_RETRYABLE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, A2ATimeoutError)


@dataclass
class CallStats:
    """Per-delegation A2A metrics (summed by the orchestrator)."""

    latency_s: float = 0.0
    retries: int = 0
    timeouts: int = 0


class A2ASpecialistClient:
    """A2A client for one remote specialist endpoint."""

    def __init__(
        self,
        url: str,
        *,
        api_key: str | None = None,
        connect_timeout: float = 5.0,
        request_timeout: float = 45.0,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        self.url = url.rstrip("/")
        self._api_key = api_key
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._max_retries = max_retries
        self._retry_base_delay = retry_base_delay

    async def send(
        self, req: SpecialistRequest, *, context_id: str
    ) -> tuple[SpecialistResult, CallStats]:
        """Delegate one investigation task; return (findings, stats).

        Retries transport failures with exponential backoff up to ``max_retries``;
        raises :class:`A2AUnavailableError`/:class:`A2ATimeoutError`/:class:`A2AProtocolError`
        on give-up — never a fabricated result."""
        stats = CallStats()
        loop = asyncio.get_event_loop()
        start = loop.time()
        attempt = 0
        last_exc: Exception | None = None
        while attempt <= self._max_retries:
            try:
                result = await asyncio.wait_for(
                    self._send_once(req, context_id), timeout=self._request_timeout
                )
                stats.latency_s = loop.time() - start
                return result, stats
            except TimeoutError:
                stats.timeouts += 1
                last_exc = A2ATimeoutError(f"{self.url} timed out after {self._request_timeout}s")
            except _RETRYABLE as exc:
                last_exc = A2AUnavailableError(f"{self.url} transport error: {exc!r}")
            except A2AProtocolError:
                raise  # a malformed/failed task is deterministic — do not retry
            except Exception as exc:  # SDK/HTTP error (e.g. 401) — typed, not retried
                stats.latency_s = loop.time() - start
                raise A2AUnavailableError(f"{self.url} request failed: {exc!r}") from exc
            attempt += 1
            if attempt <= self._max_retries:
                stats.retries += 1
                await asyncio.sleep(self._retry_base_delay * (2 ** (attempt - 1)))
                logger.warning("a2a.retry url=%s attempt=%s", self.url, attempt)
        stats.latency_s = loop.time() - start
        raise last_exc or A2AUnavailableError(f"{self.url} failed")

    async def _send_once(self, req: SpecialistRequest, context_id: str) -> SpecialistResult:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        timeout = httpx.Timeout(self._request_timeout, connect=self._connect_timeout)
        async with httpx.AsyncClient(timeout=timeout, headers=headers) as http:
            card = await A2ACardResolver(http, self.url).get_agent_card()  # discovery
            client = await create_client(
                card,
                ClientConfig(
                    httpx_client=http, streaming=True, supported_protocol_bindings=["JSONRPC"]
                ),
            )
            message = Message(
                role=Role.ROLE_USER,
                message_id=uuid4().hex,
                context_id=context_id,
                parts=[Part(text=req.model_dump_json())],
            )
            artifact_text: str | None = None
            failed = False
            async for event in client.send_message(SendMessageRequest(message=message)):
                if event.HasField("artifact_update"):
                    artifact_text = get_artifact_text(event.artifact_update.artifact)
                elif event.HasField("task"):
                    for art in event.task.artifacts:
                        artifact_text = get_artifact_text(art)
                    if event.task.status.state == TaskState.TASK_STATE_FAILED:
                        failed = True
                elif (
                    event.HasField("status_update")
                    and event.status_update.status.state == TaskState.TASK_STATE_FAILED
                ):
                    failed = True
            if failed:
                raise A2AProtocolError(f"{self.url} reported task failure")
            if not artifact_text:
                raise A2AProtocolError(f"{self.url} returned no findings artifact")
            try:
                return SpecialistResult.model_validate_json(artifact_text)
            except Exception as exc:
                raise A2AProtocolError(f"{self.url} returned unparseable artifact: {exc}") from exc

    async def discover(self) -> dict[str, object]:
        """Fetch and summarize the remote Agent Card (capability discovery)."""
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        async with httpx.AsyncClient(timeout=self._connect_timeout, headers=headers) as http:
            card = await A2ACardResolver(http, self.url).get_agent_card()
            return {
                "name": card.name,
                "skills": [s.id for s in card.skills],
                "streaming": card.capabilities.streaming,
            }
