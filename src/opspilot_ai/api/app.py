"""FastAPI application factory.

Exposes the read-only investigation surface over HTTP: list scenarios and run a
chosen architecture against the live telemetry. Execution/resolution is
intentionally NOT exposed here yet — infra-changing actions stay behind the
approval-gated pipeline (ADR-0005).

The architecture builder is injectable so the API can be tested offline with a
stub (no sim, no LLM).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import Response

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.registry import ARCHITECTURE_IDS, build_architecture
from opspilot_ai.config.settings import Settings, get_settings
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.logging import configure_logging, get_logger
from opspilot_ai.schemas.incident import Diagnosis, Incident

ArchitectureBuilder = Callable[[str], Architecture]


class DiagnoseRequest(BaseModel):
    incident_id: str
    description: str
    affected_services: list[str] = Field(default_factory=list)
    architecture: str = "router"


def create_app(
    settings: Settings | None = None,
    *,
    architecture_builder: ArchitectureBuilder | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    logger = get_logger("api")

    def default_builder(name: str) -> Architecture:
        return build_architecture(name, llm_settings=settings.llm)

    builder = architecture_builder or default_builder
    app = FastAPI(title="OpsPilot AI", version="0.1.0")

    def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
        expected = settings.api_key.get_secret_value() if settings.api_key else None
        if expected is None:
            return  # auth disabled in local dev
        if x_api_key != expected:
            raise HTTPException(status_code=401, detail="invalid or missing API key")

    @app.middleware("http")
    async def audit_log(request: Request, call_next: Callable[[Request], object]) -> Response:
        start = time.perf_counter()
        response: Response = await call_next(request)  # type: ignore[misc]
        logger.info(
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
        )
        return response

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "environment": settings.environment}

    @app.get("/scenarios")
    async def scenarios() -> list[dict[str, object]]:
        return [
            {
                "id": s.id,
                "difficulty": s.difficulty,
                "title": s.title,
                "expected_root_cause": s.expected_root_cause.model_dump(),
            }
            for s in load_scenarios()
        ]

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
        return await arch.investigate(incident)

    return app
