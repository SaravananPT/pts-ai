"""A2A specialist server — exposes one specialist role as an independent agent.

One image serves either role (``telemetry`` or ``dependency``) selected by env,
mirroring the simulation's single-image/multi-role pattern. The server publishes
an Agent Card (capability discovery), accepts A2A tasks carrying evidence, runs
the shared specialist logic (identical to V4), and returns findings as a
structured artifact. JSONRPC-over-HTTP binding only (no gRPC).
"""

from __future__ import annotations

import logging
from typing import Any

from a2a.server.agent_execution.agent_executor import AgentExecutor
from a2a.server.agent_execution.context import RequestContext
from a2a.server.events.event_queue import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    add_a2a_routes_to_fastapi,
    create_agent_card_routes,
    create_jsonrpc_routes,
)
from a2a.server.tasks.inmemory_task_store import InMemoryTaskStore
from a2a.server.tasks.task_updater import TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from opspilot_ai.a2a.specialists import (
    ROLE_DEPENDENCY,
    ROLE_TELEMETRY,
    SpecialistRequest,
    run_specialist,
)
from opspilot_ai.config.settings import get_settings

logger = logging.getLogger("opspilot_ai.a2a.server")

_JSONRPC_PATH = "/a2a/jsonrpc"

_SKILLS = {
    ROLE_TELEMETRY: AgentSkill(
        id="analyze_telemetry",
        name="Telemetry Analysis",
        description="Summarize per-service metric anomalies and list suspect services, "
        "distinguishing cause from symptom.",
        tags=["sre", "telemetry", "metrics"],
        examples=["Which services show anomalous error rate or latency?"],
    ),
    ROLE_DEPENDENCY: AgentSkill(
        id="analyze_dependencies",
        name="Dependency Analysis",
        description="Trace failures along the service dependency chain and name the likely "
        "origin (the deepest service not explained by a failing downstream).",
        tags=["sre", "dependencies", "topology"],
        examples=["Given the topology and metrics, where does the failure originate?"],
    ),
}


def build_agent_card(role: str, host: str, port: int) -> AgentCard:
    """Public Agent Card describing this specialist's identity, skills and endpoint."""
    base = f"http://{host}:{port}"
    return AgentCard(
        name=f"opspilot-{role}-specialist",
        description=f"OpsPilot {role} specialist (A2A). Analyzes incident evidence and "
        f"returns structured findings.",
        provider=AgentProvider(
            organization="PTS AI / OpsPilot", url="https://github.com/SaravananPT/pts-ai"
        ),
        version="1.0.0",
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text"],
        default_output_modes=["text", "task-status"],
        skills=[_SKILLS[role]],
        supported_interfaces=[
            AgentInterface(
                protocol_binding="JSONRPC", protocol_version="1.0", url=f"{base}{_JSONRPC_PATH}"
            ),
        ],
    )


class SpecialistAgentExecutor(AgentExecutor):
    """Runs the shared specialist logic for incoming A2A tasks.

    ``invoker`` and ``model`` are injected so tests can drive the server with a
    scripted fake offline (no LLM cost). A malformed request or an analysis error
    marks the task FAILED — never a silent empty success."""

    def __init__(self, role: str, invoker: Any, model: Any) -> None:
        self._role = role
        self._invoker = invoker
        self._model = model

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task_id = context.task_id or ""
        context_id = context.context_id or ""
        updater = TaskUpdater(event_queue, task_id, context_id)
        # Open the task (submitted -> working) with its message history.
        if context.message is not None:
            await event_queue.enqueue_event(
                Task(
                    id=task_id,
                    context_id=context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED),
                    history=[context.message],
                )
            )
        await updater.start_work()

        raw = context.get_user_input()
        try:
            req = SpecialistRequest.model_validate_json(raw)
        except Exception as exc:  # malformed request -> explicit failure, not success
            logger.warning("a2a.invalid_request role=%s err=%s", self._role, exc)
            await updater.failed(
                updater.new_agent_message(parts=[Part(text=f"invalid request: {exc}")])
            )
            return

        logger.info(
            "a2a.task role=%s task_id=%s context_id=%s incident=%s",
            self._role,
            task_id,
            context_id,
            req.incident_id,
        )
        try:
            result = await run_specialist(self._role, req, self._invoker, self._model)
        except Exception as exc:  # analysis/LLM failure -> explicit failure
            logger.error("a2a.specialist_error role=%s err=%s", self._role, exc)
            await updater.failed(updater.new_agent_message(parts=[Part(text=f"error: {exc}")]))
            return

        await updater.add_artifact(
            parts=[Part(text=result.model_dump_json())],
            name="findings",
            last_chunk=True,
        )
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        updater = TaskUpdater(event_queue, context.task_id or "", context.context_id or "")
        await updater.cancel()


class _BearerAuthMiddleware(BaseHTTPMiddleware):
    """Require ``Authorization: Bearer <key>`` on A2A invocation paths when a key
    is configured. The public Agent Card stays unauthenticated (discovery)."""

    def __init__(self, app: Any, api_key: str | None) -> None:
        super().__init__(app)
        self._key = api_key

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        if self._key and request.url.path.startswith("/a2a"):
            header = request.headers.get("authorization", "")
            if header != f"Bearer {self._key}":
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def build_app(
    role: str,
    *,
    invoker: Any | None = None,
    model: Any | None = None,
    api_key: str | None = None,
    host: str | None = None,
    port: int | None = None,
) -> FastAPI:
    """Assemble the FastAPI app serving one specialist role over A2A JSONRPC.

    ``invoker``/``model`` default to the configured Gemini/LiteLLM stack; inject
    fakes in tests. ``api_key`` defaults to ``OPSPILOT_A2A__API_KEY``. ``host``/
    ``port`` set the URL ADVERTISED in the Agent Card's interface — it must be the
    address clients actually reach the server at (A2A clients dial the card's URL,
    not the discovery URL)."""
    if role not in (ROLE_TELEMETRY, ROLE_DEPENDENCY):
        raise ValueError(f"unknown role: {role!r}")
    settings = get_settings()
    if invoker is None or model is None:
        from opspilot_ai.architectures.langchain_model import LLMInvoker, build_chat_model

        invoker = invoker or LLMInvoker.from_settings(settings.llm)
        # Same model V4 uses for its in-process specialists (fast tier), so V4 vs V5
        # differs only in transport (Phase 15, G8).
        model = model or build_chat_model(settings.llm, model_name=settings.llm.fast_model)
    if api_key is None and settings.a2a.api_key is not None:
        api_key = settings.a2a.api_key.get_secret_value()

    # The card advertises the client-reachable address (advertise_host), not the
    # uvicorn bind host (which is 0.0.0.0 in a container).
    card = build_agent_card(role, host or settings.a2a.advertise_host, port or settings.a2a.port)
    handler = DefaultRequestHandler(
        agent_executor=SpecialistAgentExecutor(role, invoker, model),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    app = FastAPI(title=f"opspilot-a2a-{role}")
    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(agent_card=card),
        jsonrpc_routes=create_jsonrpc_routes(
            request_handler=handler, rpc_url=_JSONRPC_PATH, enable_v0_3_compat=True
        ),
    )
    app.add_middleware(_BearerAuthMiddleware, api_key=api_key)
    return app
