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
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from opspilot_ai.api.console import ARCHITECTURE_CATALOG, DiagnosisHistory, benchmark_summary
from opspilot_ai.api.limits import ConcurrencyGate, TokenBucketLimiter
from opspilot_ai.api.metrics import ApiMetrics
from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.registry import ARCHITECTURE_IDS, build_architecture
from opspilot_ai.config.settings import Settings, get_settings
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.guardrails.authorization import ActionAuthorizer
from opspilot_ai.logging import configure_logging, get_logger
from opspilot_ai.memory.store import IncidentMemory
from opspilot_ai.observability import configure_observability
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.remediation.workflow import RemediationWorkflow, WorkflowError
from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.schemas.memory import MemoryRecord
from opspilot_ai.tools.topology import configured_topology, default_topology

ArchitectureBuilder = Callable[[str], Architecture]


class DiagnoseRequest(BaseModel):
    incident_id: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=4000)
    affected_services: list[str] = Field(default_factory=list, max_length=20)
    architecture: str = "router_e"
    # Replay mode (Phase 15 console): take telemetry from a DEV-split fixture
    # case instead of the live simulation. Held-out cases are never served.
    fixture_case: str | None = Field(default=None, max_length=64)
    # "mcp": the architecture reads telemetry through the real MCP client and the
    # OpsPilot MCP server (read-only tools) instead of direct calls. Same data,
    # different transport (216/216 identical diagnoses in mcp_eval).
    telemetry_transport: Literal["direct", "mcp"] = "direct"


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
        from opspilot_ai.tools.telemetry import TelemetryTool

        services = configured_topology()
        return build_architecture(
            name,
            telemetry=TelemetryTool(services.endpoints(), window_s=settings.telemetry_window_s),
            topology=services,
            llm_settings=settings.llm,
            shared_invoker=shared_invoker(),
        )

    builder = architecture_builder or default_builder
    history = DiagnosisHistory(settings.remediation_db)
    dev_cases = {c.id: c for c in build_split("dev")}

    def build_for(req: DiagnoseRequest) -> Architecture:
        """The architecture for a request, with replay telemetry when asked."""
        if req.fixture_case is None:
            return builder(req.architecture)
        case = dev_cases.get(req.fixture_case)
        if case is None:
            raise HTTPException(status_code=404, detail="unknown dev fixture case")
        if architecture_builder is not None:  # injected (tests): honour it
            return architecture_builder(req.architecture)
        return build_architecture(
            req.architecture,
            telemetry=FixtureTelemetry(case),
            llm_settings=settings.llm,
            shared_invoker=shared_invoker(),
        )

    async def diagnose_request(req: DiagnoseRequest, incident: Incident) -> Diagnosis:
        """Build the architecture for ``req`` and run it, over MCP when asked."""
        if req.telemetry_transport == "direct" or architecture_builder is not None:
            return await investigate(build_for(req), incident)
        from opspilot_ai.mcp_server import build_mcp_server
        from opspilot_ai.tools.mcp_telemetry import mcp_telemetry
        from opspilot_ai.tools.telemetry import TelemetryTool

        topology = configured_topology() if req.fixture_case is None else default_topology()
        if req.fixture_case is not None:
            case = dev_cases.get(req.fixture_case)
            if case is None:
                raise HTTPException(status_code=404, detail="unknown dev fixture case")
            backend: Any = FixtureTelemetry(case)
        else:
            backend = TelemetryTool(topology.endpoints(), window_s=settings.telemetry_window_s)
        try:
            async with mcp_telemetry(build_mcp_server(telemetry=backend, topology=topology)) as src:
                arch = build_architecture(
                    req.architecture,
                    telemetry=src,
                    topology=topology,
                    llm_settings=settings.llm,
                    shared_invoker=shared_invoker(),
                )
                diagnosis = await investigate(arch, incident)
                stats = dict(src.stats)
        except HTTPException:
            raise
        except Exception as exc:  # MCP connection/schema failure: typed, not a 500
            logger.error("diagnosis.mcp_failed", error_type=type(exc).__name__)
            raise HTTPException(
                status_code=502, detail=f"MCP telemetry failed: {type(exc).__name__}"
            ) from exc
        calls = sum(st.calls for st in stats.values())
        errors = sum(st.errors for st in stats.values())
        diagnosis.spans.extend(
            {
                "trace_id": incident.incident_id,
                "agent": "mcp",
                "name": f"mcp.{tool}",
                "duration_s": round(st.total_s, 6),
                "calls": st.calls,
                "errors": st.errors,
            }
            for tool, st in sorted(stats.items())
        )
        diagnosis.validation_notes.append(
            f"telemetry via MCP: {calls} tool calls over {len(stats)} tools, {errors} errors"
        )
        return diagnosis

    async def investigate(arch: Architecture, incident: Incident) -> Diagnosis:
        """Run an architecture; a failure (provider outage, quota, misconfigured
        model) becomes a typed 502 instead of an unhandled 500, so clients (and
        browsers, through CORS) can read it. No internals are returned."""
        try:
            return await arch.investigate(incident)
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("diagnosis.failed", error_type=type(exc).__name__, error=str(exc)[:300])
            metrics.http_requests.labels("POST", "diagnosis_failed", "502").inc()
            raise HTTPException(
                status_code=502,
                detail=f"diagnosis failed: {type(exc).__name__} (provider or architecture error; "
                "see server logs by request id)",
            ) from exc

    def _record(d: Diagnosis, req: DiagnoseRequest) -> str:
        import structlog

        rid = structlog.contextvars.get_contextvars().get("request_id")
        mode = f"replay:{req.fixture_case}" if req.fixture_case else "live"
        if req.telemetry_transport == "mcp":
            mode += "+mcp"
        record_id = history.record(d, request_id=str(rid) if rid else None, mode=mode)
        top = d.top_hypothesis
        # Local, cloud-independent trace record of every diagnosis (request_id is
        # bound by the middleware); Langfuse, when enabled, adds per-LLM-call traces.
        logger.info(
            "diagnosis.completed",
            mode=mode,
            architecture=d.architecture,
            verdict=d.verdict.value if d.verdict else None,
            root_cause=f"{top.service}/{top.fault_type}" if top else None,
            confidence=top.confidence if top else None,
            status=d.status.value,
            llm_calls=d.llm_calls,
            tool_calls=d.tool_calls,
            tokens=d.tokens,
            cost_usd=round(d.cost_usd, 6),
            latency_s=round(d.latency_s, 3),
            a2a_calls=d.a2a_calls,
            a2a_failures=d.a2a_failures,
        )
        return record_id

    topology = configured_topology()
    authorizer = ActionAuthorizer({"restart_service"}, topology.restartable())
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
                executor=DockerRestartExecutor(frozenset(topology.restartable())),
                verifier=RecoveryVerifier(tel, min_requests=1, window_s=15.0, poll_interval_s=2.0),
                watch_services=topology.names(),
                pre_check=telemetry_pre_check(
                    TelemetryTool(topology.endpoints(), window_s=settings.telemetry_window_s)
                ),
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
        incident = Incident(
            incident_id=req.incident_id,
            description=req.description,
            affected_services=req.affected_services,
        )
        diagnosis = await diagnose_request(req, incident)
        metrics.observe_diagnosis(diagnosis)
        _record(diagnosis, req)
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
        incident = Incident(
            incident_id=req.incident_id,
            description=req.description,
            affected_services=req.affected_services,
        )
        diagnosis = await diagnose_request(req, incident)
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
        diagnosis = await diagnose_request(
            req,
            Incident(
                incident_id=req.incident_id,
                description=req.description,
                affected_services=req.affected_services,
            ),
        )
        metrics.observe_diagnosis(diagnosis)
        record_id = _record(diagnosis, req)
        plan = plan_remediation(diagnosis)
        if plan.action is None:
            return {"proposal": None, "reason": plan.reason, "record_id": record_id}
        authz = authorizer.authorize(plan.action)
        if not authz.allowed:
            return {
                "proposal": None,
                "reason": f"not authorized: {authz.reason}",
                "record_id": record_id,
            }
        try:
            proposal, created = wf.propose(
                incident_id=req.incident_id,
                action=plan.action,
                diagnosis={
                    **diagnosis.model_dump(mode="json"),
                    # Replay proposals have no live system behind them: never executable.
                    "replay_case": req.fixture_case,
                },
                proposed_by=role,
                idempotency_key=idempotency_key,
            )
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        response.status_code = 201 if created else 200
        if created:
            metrics.remediation.labels("proposed").inc()
        return {"proposal": proposal.public(), "created": created, "record_id": record_id}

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
        # Separation of duties needs two distinct credentials. Without an operator
        # key, anyone (the approver included) could have proposed anonymously.
        if operator_key is None or approver_key is None or _same(operator_key, approver_key):
            raise HTTPException(
                status_code=403,
                detail="execution needs two different keys: OPSPILOT_API_KEY (operator) and "
                "OPSPILOT_APPROVER_API_KEY (approver)",
            )
        wf = get_workflow()
        try:
            stored = wf.get(proposal_id)
            if stored.proposed_by != ROLE_OPERATOR:
                raise HTTPException(
                    status_code=403, detail="proposal was not made by an authenticated operator"
                )
            if stored.diagnosis.get("replay_case"):
                raise HTTPException(
                    status_code=409,
                    detail="replay-mode proposal: diagnosed from recorded telemetry, so there "
                    "is no live system to act on or verify",
                )
            p = await wf.execute(proposal_id, actor=role)
        except WorkflowError as exc:
            raise _wf_error(exc) from exc
        metrics.remediation.labels(p.state).inc()
        return {"proposal": p.public()}

    # --- console (Phase 15) -------------------------------------------------
    @app.get("/architectures")
    async def architectures() -> list[dict[str, object]]:
        return [
            {"id": a, "family": f, "description": d, "uses_llm": llm}
            for a, (f, d, llm) in ARCHITECTURE_CATALOG.items()
            if a in ARCHITECTURE_IDS
        ]

    @app.get("/fixtures", dependencies=[Depends(require_api_key)])
    async def fixtures() -> list[dict[str, str]]:
        """DEV-split cases usable in replay mode. Family and ground truth are not
        returned: a client (or agent) of this API must not see the answers."""
        return [{"id": c.id, "symptom": c.symptom_description()} for c in dev_cases.values()]

    @app.get("/topology", dependencies=[Depends(require_api_key)])
    async def topology_view(fixture_case: str | None = None) -> dict[str, Any]:
        """Service graph + current health: live from the simulation, or from a
        replay fixture. Unreachable services are reported, never hidden."""
        import asyncio

        if fixture_case is not None:
            case = dev_cases.get(fixture_case)
            if case is None:
                raise HTTPException(status_code=404, detail="unknown dev fixture case")
            source: Any = FixtureTelemetry(case)
            mode = f"replay:{fixture_case}"
        else:
            from opspilot_ai.tools.telemetry import TelemetryTool

            source = TelemetryTool(topology.endpoints(), timeout_s=2.0)
            mode = "live"

        async def one(name: str) -> dict[str, Any]:
            try:
                m = await asyncio.wait_for(source.fetch_metrics(name), 3.0)
                return {
                    "reachable": m.reachable,
                    "error_rate": m.error_rate,
                    "avg_latency_s": m.avg_latency_s,
                    "requests": m.total_requests,
                }
            except Exception:
                return {"reachable": False, "error_rate": None, "avg_latency_s": None}

        names = topology.names()
        health = await asyncio.gather(*(one(n) for n in names))
        return {
            "mode": mode,
            "services": [
                {"name": s.name, "depends_on": list(s.depends_on), **h}
                for s, h in zip(topology.services, health, strict=True)
            ],
        }

    @app.get("/history", dependencies=[Depends(require_api_key)])
    async def history_list(limit: int = 50) -> list[dict[str, Any]]:
        return history.recent(limit)

    @app.get("/history/{record_id}", dependencies=[Depends(require_api_key)])
    async def history_get(record_id: str) -> dict[str, Any]:
        rec = history.get(record_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="unknown record")
        return rec

    @app.get("/remediation/proposals", dependencies=[Depends(require_api_key)])
    async def proposals_list(limit: int = 50) -> list[dict[str, Any]]:
        return [p.public() for p in get_workflow().list_recent(limit)]

    @app.get("/benchmarks", dependencies=[Depends(require_api_key)])
    async def benchmarks() -> dict[str, Any]:
        from pathlib import Path

        return benchmark_summary(Path(settings.benchmarks_dir))

    @app.get("/incidents", dependencies=[Depends(require_api_key)])
    async def incidents(limit: int = 20) -> list[MemoryRecord]:
        if memory is None:
            return []
        return memory.recent(limit)

    from fastapi.middleware.cors import CORSMiddleware

    # Added LAST so it is the OUTERMOST middleware: 401/413/429 responses from the
    # inner middlewares still carry CORS headers, so the browser can read them.
    # Explicit origin allowlist (no wildcard), only the headers the console sends.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api_cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-API-Key", "Idempotency-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )

    return app
