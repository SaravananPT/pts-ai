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
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_artifact_text
from a2a.types import (
    CancelTaskRequest,
    ListTasksRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    TaskState,
)

from opspilot_ai.a2a.auth import mint_token
from opspilot_ai.a2a.errors import A2AError, A2AProtocolError, A2ATimeoutError, A2AUnavailableError
from opspilot_ai.a2a.specialists import SpecialistRequest, SpecialistResult

logger = logging.getLogger("opspilot_ai.a2a.client")

# Transport-level failures worth retrying (a FAILED *task* is NOT retried).
_RETRYABLE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, A2ATimeoutError)


@dataclass
class CallStats:
    """Per-delegation A2A metrics (summed by the orchestrator)."""

    latency_s: float = 0.0  # full round trip incl. remote inference and retries
    retries: int = 0
    timeouts: int = 0
    # Phase 15 attribution (client side, summed over attempts except last_rpc_s).
    discovery_s: float = 0.0  # Agent Card fetch (new connection each attempt)
    setup_s: float = 0.0  # A2A client construction
    rpc_s: float = 0.0  # message/send stream, all attempts
    last_rpc_s: float = 0.0  # the attempt that produced the result
    cancel_sent: bool = False  # tasks/cancel delivered to the agent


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
        expected_identity: str | None = None,
        skill: str | None = None,
        jwt_secret: str | None = None,
        jwt_issuer: str = "opspilot-orchestrator",
        jwt_ttl_seconds: int = 60,
    ) -> None:
        self.url = url.rstrip("/")
        self._api_key = api_key
        # Phase 15 (G9): who we expect to talk to and what we ask it to do. The card
        # must name `expected_identity` and advertise THIS origin, or no credential
        # is ever sent (a spoofed/redirecting card could otherwise harvest it).
        self._expected_identity = expected_identity
        self._skill = skill
        self._jwt_secret = jwt_secret
        self._jwt_issuer = jwt_issuer
        self._jwt_ttl = jwt_ttl_seconds
        if jwt_secret and not (expected_identity and skill):
            raise ValueError("JWT auth requires expected_identity (audience) and skill")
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
        loop = asyncio.get_running_loop()
        start = loop.time()
        attempt = 0
        last_exc: A2AError | None = None
        while attempt <= self._max_retries:
            try:
                result = await asyncio.wait_for(
                    self._send_once(req, context_id, stats), timeout=self._request_timeout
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
                err = A2AUnavailableError(f"{self.url} request failed: {exc!r}")
                err.stats = stats
                raise err from exc
            attempt += 1
            if attempt <= self._max_retries:
                stats.retries += 1
                await asyncio.sleep(self._retry_base_delay * (2 ** (attempt - 1)))
                logger.warning("a2a.retry url=%s attempt=%s", self.url, attempt)
        stats.latency_s = loop.time() - start
        final = last_exc or A2AUnavailableError(f"{self.url} failed")
        final.stats = stats
        raise final

    def _auth_headers(self) -> dict[str, str]:
        """A fresh credential per attempt: JWT if configured, else the static key."""
        if self._jwt_secret:
            assert self._expected_identity is not None and self._skill is not None
            token = mint_token(
                self._jwt_secret,
                issuer=self._jwt_issuer,
                audience=self._expected_identity,
                skill=self._skill,
                ttl_s=self._jwt_ttl,
            )
            return {"Authorization": f"Bearer {token}"}
        if self._api_key:
            return {"Authorization": f"Bearer {self._api_key}"}
        return {}

    def _check_card(self, card: Any) -> None:
        """Trust check BEFORE any credential leaves this process (fail closed).

        A2A clients dial the URL the card advertises, not the discovery URL. If a
        card advertised another host, the credential would go there. So the
        JSONRPC interface must share the configured scheme/host/port, and the card
        must carry the identity we mean to authenticate to."""
        if self._expected_identity and card.name != self._expected_identity:
            raise A2AProtocolError(
                f"{self.url} agent card identity {card.name!r} != expected "
                f"{self._expected_identity!r}"
            )
        want = urlsplit(self.url)
        jsonrpc = [
            i.url for i in card.supported_interfaces if i.protocol_binding.upper() == "JSONRPC"
        ]
        if not jsonrpc:
            raise A2AProtocolError(f"{self.url} agent card advertises no JSONRPC interface")
        for url in jsonrpc:
            got = urlsplit(url)
            if (got.scheme, got.hostname, got.port) != (want.scheme, want.hostname, want.port):
                raise A2AProtocolError(
                    f"{self.url} agent card advertises untrusted endpoint {url!r}; "
                    f"refusing to send credentials"
                )

    async def _find_task_id(
        self, client: Any, http: httpx.AsyncClient, context_id: str, message_id: str
    ) -> str:
        for _ in range(3):  # the task may still be registering on the agent
            http.headers.update(self._auth_headers())  # fresh jti per request
            page = await client.list_tasks(
                ListTasksRequest(context_id=context_id, history_length=1)
            )
            for task in page.tasks:
                if any(m.message_id == message_id for m in task.history):
                    return str(task.id)
            await asyncio.sleep(0.2)
        return ""

    async def _cancel_remote(
        self,
        client: Any,
        http: httpx.AsyncClient,
        task_id: str,
        context_id: str = "",
        message_id: str = "",
    ) -> bool:
        """Best-effort ``tasks/cancel`` so an abandoned task stops spending model
        quota on the agent. A FRESH credential is required: the original JWT's jti
        is already consumed, and replay protection would reject it."""
        try:
            if not task_id:
                # Cancelled before the first stream event arrived: we never learned
                # the task id. Find OUR task by its message id (not just the shared
                # context id, which a concurrent delegation could also use).
                task_id = await asyncio.wait_for(
                    self._find_task_id(client, http, context_id, message_id), 1.5
                )
                if not task_id:
                    return False
            http.headers.update(self._auth_headers())
            await asyncio.wait_for(client.cancel_task(CancelTaskRequest(id=task_id)), 2.0)
        except BaseException as exc:  # never mask the original cancellation
            logger.warning("a2a.cancel_failed url=%s task=%s err=%r", self.url, task_id, exc)
            return False
        logger.info("a2a.cancel_sent url=%s task=%s", self.url, task_id)
        return True

    async def _send_once(
        self, req: SpecialistRequest, context_id: str, stats: CallStats | None = None
    ) -> SpecialistResult:
        stats = stats if stats is not None else CallStats()
        timeout = httpx.Timeout(self._request_timeout, connect=self._connect_timeout)
        # Discovery is public: fetch the card WITHOUT credentials, then validate it.
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=timeout) as anon:
            card = await A2ACardResolver(anon, self.url).get_agent_card()
        self._check_card(card)
        stats.discovery_s += time.perf_counter() - t0
        trace_headers = {"X-Request-ID": req.trace_id} if req.trace_id else {}
        async with httpx.AsyncClient(
            timeout=timeout, headers={**self._auth_headers(), **trace_headers}
        ) as http:
            t1 = time.perf_counter()
            client = await create_client(
                card,
                ClientConfig(
                    httpx_client=http, streaming=True, supported_protocol_bindings=["JSONRPC"]
                ),
            )
            stats.setup_s += time.perf_counter() - t1
            message = Message(
                role=Role.ROLE_USER,
                message_id=uuid4().hex,
                context_id=context_id,
                parts=[Part(text=req.model_dump_json())],
            )
            artifact_text: str | None = None
            failed = False
            task_id = ""
            t2 = time.perf_counter()
            try:
                async for event in client.send_message(SendMessageRequest(message=message)):
                    if event.HasField("artifact_update"):
                        task_id = task_id or event.artifact_update.task_id
                        artifact_text = get_artifact_text(event.artifact_update.artifact)
                    elif event.HasField("task"):
                        task_id = task_id or event.task.id
                        for art in event.task.artifacts:
                            artifact_text = get_artifact_text(art)
                        if event.task.status.state == TaskState.TASK_STATE_FAILED:
                            failed = True
                    elif event.HasField("status_update"):
                        task_id = task_id or event.status_update.task_id
                        if event.status_update.status.state == TaskState.TASK_STATE_FAILED:
                            failed = True
            except asyncio.CancelledError:
                # Our timeout fired or the investigation was cancelled upstream:
                # propagate the cancellation to the agent, then re-raise.
                stats.cancel_sent = await self._cancel_remote(
                    client, http, task_id, context_id, message.message_id
                )
                raise
            finally:
                elapsed = time.perf_counter() - t2
                stats.rpc_s += elapsed
                stats.last_rpc_s = elapsed
            if failed:
                raise A2AProtocolError(f"{self.url} reported task failure")
            if not artifact_text:
                raise A2AProtocolError(f"{self.url} returned no findings artifact")
            try:
                return SpecialistResult.model_validate_json(artifact_text)
            except Exception as exc:
                raise A2AProtocolError(f"{self.url} returned unparseable artifact: {exc}") from exc

    async def discover(self) -> dict[str, object]:
        """Fetch and summarize the remote Agent Card (public; no credentials sent)."""
        async with httpx.AsyncClient(timeout=self._connect_timeout) as http:
            card = await A2ACardResolver(http, self.url).get_agent_card()
            self._check_card(card)
            return {
                "name": card.name,
                "skills": [s.id for s in card.skills],
                "streaming": card.capabilities.streaming,
            }
