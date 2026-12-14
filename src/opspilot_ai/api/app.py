"""FastAPI application factory.

Exposes the read-only investigation surface over HTTP: list scenarios and run a
chosen architecture against the live telemetry. Execution/resolution is
intentionally NOT exposed here yet — infra-changing actions stay behind the
approval-gated pipeline (ADR-0005).

The architecture builder is injectable so the API can be tested offline with a
stub (no sim, no LLM).
"""

from __future__ import annotations

import hmac
import time
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from opspilot_ai.api.limits import ConcurrencyGate, TokenBucketLimiter
from opspilot_ai.api.metrics import ApiMetrics
from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.registry import ARCHITECTURE_IDS, build_architecture
from opspilot_ai.config.settings import Settings, get_settings
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.logging import configure_logging, get_logger
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.observability import configure_observability
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.remediation.workflow import RemediationWorkflow, WorkflowError
from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.schemas.memory import MemoryRecord
from opspilot_ai.tools.topology import default_topology

ArchitectureBuilder = Callable[[str], Architecture]


class DiagnoseRequest(BaseModel):
    incident_id: str
    description: str
    affected_services: list[str] = Field(default_factory=list)
    architecture: str = "router"


class DecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=500)


ROLE_OPERATOR = "operator"
ROLE_APPROVER = "approver"


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def create_app(
    settings: Settings | None = None,
    *,
    architecture_builder: ArchitectureBuilder | None = None,
    memory: IncidentMemory | None = None,
    workflow: RemediationWorkflow | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    configure_observability(settings)
    logger = get_logger("api")

    # One shared LLMInvoker (and its client-side RateLimiter) for the whole app,
    # reused across every concurrent request (P12-4). Building a fresh invoker per
    # request would give each its own rate limiter, so concurrent requests could
    # collectively blow the provider's free-tier RPM. Built lazily on first LLM
    # use so a V1-only / stubbed deployment never imports LangChain.
    shared_state: dict[str, object] = {}

    def shared_invoker() -> object:
        if "invoker" not in shared_state:
            from opspilot_ai.architectures.langchain_model import LLMInvoker

            shared_state["invoker"] = LLMInvoker.from_settings(settings.llm)
        return shared_state["invoker"]

    def default_builder(name: str) -> Architecture:
        return build_architecture(name, llm_settings=settings.llm, shared_invoker=shared_invoker())

    builder = architecture_builder or default_builder
    topology = default_topology()
    authorizer = ActionAuthorizer({"restart_service"}, topology.names())
    app = FastAPI(title="PTS AI — OpsPilot", version="0.1.0")
    metrics = ApiMetrics()
    limiter = TokenBucketLimiter(settings.api_rate_per_minute, settings.api_burst)
    diagnosis_gate = ConcurrencyGate(settings.api_max_concurrent_diagnoses)
    _unlimited = ("/health", "/ready", "/metrics")
    _expensive = ("/diagnose", "/resolve", "/remediation/proposals")

    operator_key = settings.api_key.get_secret_value() if settings.api_key else None
    approver_key = (
        settings.approver_api_key.get_secret_value() if settings.approver_api_key else None
    )

    def caller_role(x_api_key: str | None = Header(default=None)) -> str:
        """Role from the presented key, compared in constant time (Phase 15 fix:
        was ``!=``). No operator key configured = local dev: anonymous operator."""
        if x_api_key is not None:
            if approver_key is not None and _same(x_api_key, approver_key):
                return ROLE_APPROVER
            if operator_key is not None and _same(x_api_key, operator_key):
                return ROLE_OPERATOR
            raise HTTPException(status_code=401, detail="invalid or missing API key")
        if operator_key is None:
            return "anonymous"
        raise HTTPException(status_code=401, detail="invalid or missing API key")

    def require_api_key(role: str = Depends(caller_role)) -> str:
        return role

    def require_approver(role: str = Depends(caller_role)) -> str:
        # Fails closed: without a configured approver key nobody can approve.
        if role != ROLE_APPROVER:
            raise HTTPException(status_code=403, detail="approver role required")
        return role

    wf_state: dict[str, RemediationWorkflow] = {}

    def get_workflow() -> RemediationWorkflow:
        if workflow is not None:
            return workflow
        if "wf" not in wf_state:
            from opspilot_ai.remediation.executor import DockerRestartExecutor
            from opspilot_ai.remediation.workflow import telemetry_pre_check
            from opspilot_ai.tools.telemetry import TelemetryTool
            from opspilot_ai.verification.verifier import RecoveryVerifier

            tel = TelemetryTool(topology.endpoints())
            wf_state["wf"] = RemediationWorkflow(
                settings.remediation_db,
                executor=DockerRestartExecutor(frozenset(topology.names())),
                verifier=RecoveryVerifier(tel, min_requests=1, window_s=15.0, poll_interval_s=2.0),
                watch_services=topology.names(),
                pre_check=telemetry_pre_check(tel),
            )
            # Crash recovery on first use: executions interrupted by a previous
            # process are resolved (never silently re-run).
            recovered = wf_state["wf"].recover_interrupted()
            if any(recovered.values()):
                logger.warning("remediation.recovered_interrupted", **recovered)
        return wf_state["wf"]

    def _identity(request: Request) -> str:
        # Only a key that matches a configured key names an identity; random keys
        # fall back to the client address, so they cannot mint fresh buckets.
        presented = request.headers.get("x-api-key")
        if presented is not None:
            if approver_key is not None and _same(presented, approver_key):
                return "role:approver"
            if operator_key is not None and _same(presented, operator_key):
                return "role:operator"
        return f"ip:{request.client.host if request.client else 'unknown'}"

    @app.middleware("http")
    async def protect(request: Request, call_next: Callable[[Request], object]) -> Response:
        """Size limit, per-identity rate limit, and the diagnosis concurrency cap."""
        path = request.url.path
        if path in _unlimited:
            return await call_next(request)  # type: ignore[no-any-return, misc]
        if request.method in ("POST", "PUT", "PATCH"):
            length = request.headers.get("content-length")
            if length is None:
                return JSONResponse({"detail": "Content-Length required"}, status_code=411)
            if not length.isdigit() or int(length) > settings.api_max_body_bytes:
                return JSONResponse({"detail": "request body too large"}, status_code=413)
        allowed, retry_after = limiter.try_acquire(_identity(request))
        if not allowed:
            metrics.http_requests.labels(request.method, "rate_limited", "429").inc()
            return JSONResponse(
                {"detail": "rate limit exceeded"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        expensive = request.method == "POST" and path in _expensive
        if expensive and not diagnosis_gate.try_enter():
            return JSONResponse(
                {"detail": "too many concurrent diagnoses; retry shortly"},
                status_code=429,
                headers={"Retry-After": "5"},
            )
        try:
            return await call_next(request)  # type: ignore[no-any-return, misc]
        finally:
            if expensive:
                diagnosis_gate.leave()

    @app.middleware("http")
    async def audit_log(request: Request, call_next: Callable[[Request], object]) -> Response:
        """Correlation ID + structured access log + Prometheus HTTP metrics.

        The request id comes from ``X-Request-ID`` (if it is a sane token) or a new
        uuid. It is bound to structlog's contextvars, so EVERY log line written
        while handling the request carries it, and it is echoed in the response."""
        import structlog

        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=rid)
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)  # type: ignore[misc]
        finally:
            structlog.contextvars.unbind_contextvars("request_id")
        elapsed = time.perf_counter() - start
        route = getattr(request.scope.get("route"), "path", "unmatched")  # template, not raw path
        metrics.http_requests.labels(request.method, route, str(response.status_code)).inc()
        metrics.http_latency.labels(route).observe(elapsed)
        response.headers["X-Request-ID"] = rid
        logger.info(
            "request",
            request_id=rid,
            method=request.method,
            path=route,
            status=response.status_code,
            latency_ms=round(elapsed * 1000, 2),
        )
        return response

    @app.get("/metrics")
    async def prometheus_metrics() -> Response:
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        """Readiness (vs /health liveness): the workflow store must be usable."""
        try:
            get_workflow().find_by_key("__readiness_probe__")
        except Exception as exc:
            raise HTTPException(status_code=503, detail="remediation store unavailable") from exc
        return {"status": "ready"}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "environment": settings.environment}

    @app.get("/scenarios")
    async def scenarios(
        include_ground_truth: bool = False, role: str = Depends(caller_role)
    ) -> list[dict[str, object]]:
        """Scenario catalogue. Ground truth (the expected root cause) is omitted by
        default (Phase 15): any client of the diagnosis API, including an agent,
        could otherwise read the answers. Evaluation tooling can ask for it
        explicitly with ``include_ground_truth=true``."""
        out: list[dict[str, object]] = []
        for s in load_scenarios():
            row: dict[str, object] = {"id": s.id, "difficulty": s.difficulty, "title": s.title}
            if include_ground_truth:
                row["expected_root_cause"] = s.expected_root_cause.model_dump()
            out.append(row)
        return out

    @app.post("/diagnose", dependencies=[Depends(require_api_key)])
    async def diagnose(req: DiagnoseRequest) -> Diagnosis:
        if req.architecture not in ARCHITECTURE_IDS:
            raise HTTPException(
                status_code=400,
                detail=f"unknown architecture '{req.architecture}'; valid: {ARCHITECTURE_IDS}",
            )
        arch = builder(req.architecture)
        incident = Incident(
            incident_id=req.incident_id,
            description=req.description,
            affected_services=req.affected_services,
        )
        diagnosis = await arch.investigate(incident)
        metrics.observe_diagnosis(diagnosis)
        return diagnosis

    @app.post("/resolve", dependencies=[Depends(require_api_key)])
    async def resolve(req: DiagnoseRequest) -> dict[str, object]:
        """DRY-RUN: diagnose + propose + authorize. Execution is deliberately NOT
        exposed over HTTP — infra-changing actions stay behind the approval-gated
        pipeline (ADR-0005). Returns the plan a human would then approve."""
        if req.architecture not in ARCHITECTURE_IDS:
            raise HTTPException(
                status_code=400, detail=f"unknown architecture '{req.architecture}'"
            )
        arch = builder(req.architecture)
        incident = Incident(
            incident_id=req.incident_id,
            description=req.description,
            affected_services=req.affected_services,
        )
        diagnosis = await arch.investigate(incident)
        plan = plan_remediation(diagnosis)
        action = plan.action
        authz = authorizer.authorize(action) if action else None
        return {
            "diagnosis": diagnosis.model_dump(),
            "proposed_action": action.model_dump() if action else None,
            "plan_reason": plan.reason,
            "authorized": authz.allowed if authz else False,
            "authorization_reason": authz.reason if authz else plan.reason,
            "note": "dry-run: execution requires human approval via the resolution "
            "pipeline (CLI `make resolve`), not over HTTP",
        }

    # --- Phase 15: durable, approval-gated remediation workflow ---------------
    def _wf_error(exc: WorkflowError) -> HTTPException:
        return HTTPException(status_code=exc.status, detail=str(exc))

    @app.post("/remediation/proposals")
    async def propose(
        req: DiagnoseRequest,
        response: Response,
        role: str = Depends(require_api_key),
        idempotency_key: str | None = Header(default=None, max_length=128),
    ) -> dict[str, Any]:
        """Diagnose, plan (deterministic) and authorize, then store a PROPOSAL.
        Nothing executes here. Repeating the request with the same
        ``Idempotency-Key`` returns the original proposal."""
        if req.architecture not in ARCHITECTURE_IDS:
            raise HTTPException(
                status_code=400, detail=f"unknown architecture '{req.architecture}'"
            )
        wf = get_workflow()
        if idempotency_key:
            # A retried request must not re-run diagnosis (LLM cost) or re-propose.
            existing = wf.find_by_key(idempotency_key)
            if existing is not None:
                if existing.incident_id != req.incident_id:
                    raise HTTPException(
                        status_code=422, detail="idempotency key reused for a different incident"
                    )
                return {"proposal": existing.public(), "created": False}
        diagnosis = await builder(req.architecture).investigate(
            Incident(
                incident_id=req.incident_id,
                description=req.description,
                affected_services=req.affected_services,
            )
        )
        metrics.observe_diagnosis(diagnosis)
        plan = plan_remediation(diagnosis)
        if plan.action is None:
            return {"proposal": None, "reason": plan.reason}
        authz = authorizer.authorize(plan.action)
        if not authz.allowed:
            return {"proposal": None, "reason": f"not authorized: {authz.reason}"}
        try:
            proposal, created = wf.propose(
                incident_id=req.incident_id,
                action=plan.action,
                diagnosis=diagnosis.model_dump(mode="json"),
                proposed_by=role,
                idempotency_key=idempotency_key,
            )
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        response.status_code = 201 if created else 200
        if created:
            metrics.remediation.labels("proposed").inc()
        return {"proposal": proposal.public(), "created": created}

    @app.get("/remediation/proposals/{proposal_id}")
    async def get_proposal(
        proposal_id: str, role: str = Depends(require_api_key)
    ) -> dict[str, Any]:
        wf = get_workflow()
        try:
            p = wf.get(proposal_id)
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        return {"proposal": p.public(), "audit": wf.audit_trail(proposal_id)}

    @app.post("/remediation/proposals/{proposal_id}/decision")
    async def decide(
        proposal_id: str, req: DecisionRequest, role: str = Depends(require_approver)
    ) -> dict[str, Any]:
        try:
            p = get_workflow().decide(
                proposal_id, approve=req.approve, approver=role, note=req.note
            )
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        metrics.remediation.labels(p.state).inc()
        return {"proposal": p.public()}

    @app.post("/remediation/proposals/{proposal_id}/execute")
    async def execute(proposal_id: str, role: str = Depends(require_approver)) -> dict[str, Any]:
        if not settings.remediation_execution_enabled:
            raise HTTPException(
                status_code=403,
                detail="remediation execution over HTTP is disabled "
                "(OPSPILOT_REMEDIATION_EXECUTION_ENABLED)",
            )
        try:
            p = await get_workflow().execute(proposal_id, actor=role)
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        metrics.remediation.labels(p.state).inc()
        return {"proposal": p.public()}

    @app.get("/incidents", dependencies=[Depends(require_api_key)])
    async def incidents(limit: int = 20) -> list[MemoryRecord]:
        if memory is None:
            return []
        return memory.recent(limit)

    return app
