"""Per-service configuration, driven entirely by environment variables.

One codebase runs every service; the env decides which role a container plays
(its name, port, business endpoint, and downstream dependencies). This keeps the
simulation DRY and the image count at one.
"""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Dependency(BaseModel):
    """A downstream service this service calls as part of its business flow."""

    name: str
    url: str
    path: str = "/"


class ServiceConfig(BaseSettings):
    """Configuration for a single simulated service.

    Example (order-service)::

        SIM_SERVICE_NAME=order-service
        SIM_PORT=8081
        SIM_BUSINESS_PATH=/orders
        SIM_DEPENDENCIES=[{"name":"payment-service","url":"http://payment-service:8082","path":"/payments"}]
    """

    model_config = SettingsConfigDict(env_prefix="SIM_", extra="ignore")

    service_name: str = "api-gateway"
    port: int = 8080
    business_path: str = "/checkout"
    # NoDecode: let our validator parse the env value (so "" means no deps,
    # not a JSON error).
    dependencies: Annotated[list[Dependency], NoDecode] = Field(default_factory=list)

    # Latency floor (ms) that healthy business logic always spends, to make
    # baseline telemetry realistic.
    base_latency_ms: int = 15
    # Timeout (seconds) applied when calling each downstream dependency.
    dependency_timeout_s: float = 3.0

    @field_validator("dependencies", mode="before")
    @classmethod
    def _parse_dependencies(cls, value: object) -> object:
        """Accept a JSON string (how env vars arrive) or an already-parsed list."""
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return []
            return json.loads(value)
        return value


def load_config() -> ServiceConfig:
    """Load this service's configuration from the environment."""
    return ServiceConfig()
