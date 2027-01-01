"""Service dependency graph: the built-in simulation, or your own services from a file.

Used for cascade reasoning (which failures are causes vs. symptoms) and to know
each service's HTTP endpoint. Set ``OPSPILOT_TOPOLOGY_FILE`` to a JSON file shaped like
``Topology`` to diagnose other services (see ``examples/topology.json``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ServiceNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
    url: str = Field(pattern=r"^https?://")
    depends_on: list[str] = Field(default_factory=list)
    # Only the built-in demo services can be restarted: the executor restarts local
    # demo containers, never the systems listed in a custom file.
    restartable: bool = False


class Topology(BaseModel):
    model_config = ConfigDict(extra="forbid")

    services: list[ServiceNode] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names = [s.name for s in self.services]
        if len(names) != len(set(names)):
            raise ValueError("duplicate service name")
        unknown = sorted({d for s in self.services for d in s.depends_on} - set(names))
        if unknown:
            raise ValueError(f"depends_on names unknown services: {unknown}")
        return self

    def restartable(self) -> list[str]:
        return [s.name for s in self.services if s.restartable]

    def names(self) -> list[str]:
        return [s.name for s in self.services]

    def get(self, name: str) -> ServiceNode:
        for s in self.services:
            if s.name == name:
                return s
        raise KeyError(name)

    def endpoints(self) -> dict[str, str]:
        return {s.name: s.url for s in self.services}

    def entry_services(self) -> list[str]:
        """Services nothing else depends on (the top of the call graph)."""
        depended_on = {dep for s in self.services for dep in s.depends_on}
        return [s.name for s in self.services if s.name not in depended_on]


def configured_topology() -> Topology:
    """The operator's services when a file is configured, else the simulation.

    Used by the running product. Evaluations call ``default_topology`` directly, so
    their results never depend on local configuration."""
    from opspilot_ai.config.settings import get_settings

    path = get_settings().topology_file
    if not path:
        return default_topology()
    topology = Topology.model_validate_json(Path(path).read_text())
    if topology.restartable():
        raise ValueError(
            "restartable is not supported in a topology file: there is no executor for your "
            "own infrastructure yet, so custom services are diagnosis-only"
        )
    return topology


def default_topology(host: str = "localhost", port_offset: int | None = None) -> Topology:
    """The Phase-2 simulation: api-gateway -> order-service -> payment-service.

    ``port_offset`` defaults to ``settings.sim_port_offset`` (0: ports 8080-8082)."""
    if port_offset is None:
        from opspilot_ai.config.settings import get_settings

        port_offset = get_settings().sim_port_offset
    p = 8080 + port_offset
    return Topology(
        services=[
            ServiceNode(
                name="api-gateway",
                url=f"http://{host}:{p}",
                depends_on=["order-service"],
                restartable=True,
            ),
            ServiceNode(
                name="order-service",
                url=f"http://{host}:{p + 1}",
                depends_on=["payment-service"],
                restartable=True,
            ),
            ServiceNode(
                name="payment-service",
                url=f"http://{host}:{p + 2}",
                depends_on=[],
                restartable=True,
            ),
        ]
    )
