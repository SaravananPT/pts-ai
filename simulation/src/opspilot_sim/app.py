"""FastAPI application factory shared by every simulated service.

The same app runs as api-gateway, order-service, or payment-service depending on
:class:`ServiceConfig`. Each instance: serves a business endpoint that calls its
downstream dependencies, exposes health/metrics, and applies injected faults.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from opspilot_sim.clients import DependencyError, call_dependency
from opspilot_sim.config import ServiceConfig, load_config
from opspilot_sim.faults import Fault, FaultInjectedError, FaultStore, FaultType
from opspilot_sim.telemetry import (
    RECENT_LOGS,
    REQUEST_LATENCY,
    REQUESTS,
    TRACE_HEADER,
    configure_logging,
    get_logger,
    new_trace_id,
    set_trace_id,
)


def create_app(config: ServiceConfig | None = None) -> FastAPI:
    config = config or load_config()
    configure_logging(config.service_name)
    logger = get_logger()
    faults = FaultStore(config.service_name)
    app = FastAPI(title=f"opspilot-sim:{config.service_name}")

    @app.middleware("http")
    async def telemetry_mw(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        trace_id = request.headers.get(TRACE_HEADER) or new_trace_id()
        set_trace_id(trace_id)
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - start
        path = request.url.path
        REQUESTS.labels(
            service=config.service_name,
            method=request.method,
            path=path,
            status=str(response.status_code),
        ).inc()
        REQUEST_LATENCY.labels(service=config.service_name, path=path).observe(elapsed)
        response.headers[TRACE_HEADER] = trace_id
        logger.info(
            "request",
            method=request.method,
            path=path,
            status=response.status_code,
            latency_ms=round(elapsed * 1000, 2),
        )
        return response

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": config.service_name}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        return {"status": "ready", "service": config.service_name}

    @app.get("/metrics")
    async def metrics() -> Response:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/_debug/logs")
    async def logs(limit: int = 100) -> dict[str, object]:
        recent = list(RECENT_LOGS)[-limit:]
        return {"service": config.service_name, "count": len(recent), "logs": recent}

    @app.get("/_control/fault")
    async def list_faults() -> dict[str, object]:
        return {"service": config.service_name, "faults": [f.model_dump() for f in faults.active()]}

    @app.post("/_control/fault")
    async def inject_fault(fault: Fault) -> dict[str, str]:
        faults.set(fault)
        return {"status": "injected", "type": fault.type.value}

    @app.delete("/_control/fault")
    async def clear_faults(fault_type: FaultType | None = None) -> dict[str, str]:
        faults.clear(fault_type)
        return {"status": "cleared", "type": fault_type.value if fault_type else "all"}

    @app.post(config.business_path)
    async def business() -> Response:
        """The service's business operation: apply faults, call dependencies."""
        try:
            await faults.apply()
        except FaultInjectedError as exc:
            logger.error("business.injected_error", error=str(exc))
            return JSONResponse(
                status_code=503,
                content={"service": config.service_name, "error": "injected_error"},
            )

        downstream: list[dict[str, object]] = []
        for dep in config.dependencies:
            try:
                result = await call_dependency(
                    config.service_name, dep, config.dependency_timeout_s
                )
                downstream.append(result)
            except DependencyError as exc:
                return JSONResponse(
                    status_code=502,
                    content={
                        "service": config.service_name,
                        "error": "dependency_failure",
                        "dependency": exc.dependency,
                        "reason": exc.reason,
                    },
                )
        return JSONResponse(
            status_code=200,
            content={"service": config.service_name, "status": "ok", "downstream": downstream},
        )

    logger.info(
        "service.started",
        port=config.port,
        business_path=config.business_path,
        dependencies=[d.name for d in config.dependencies],
    )
    return app
