"""Service dependency graph for the simulated environment.

Used for cascade reasoning (which failures are causes vs. symptoms) and to know
each service's HTTP endpoint. Static for now; a later phase can discover it.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ServiceNode(BaseModel):
    name: str
    url: str
    depends_on: list[str] = Field(default_factory=list)


class Topology(BaseModel):
    services: list[ServiceNode]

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


def default_topology(host: str = "localhost") -> Topology:
    """The Phase-2 simulation: api-gateway -> order-service -> payment-service."""
    return Topology(
        services=[
            ServiceNode(
                name="api-gateway",
                url=f"http://{host}:8080",
                depends_on=["order-service"],
            ),
            ServiceNode(
                name="order-service",
                url=f"http://{host}:8081",
                depends_on=["payment-service"],
            ),
            ServiceNode(name="payment-service", url=f"http://{host}:8082", depends_on=[]),
        ]
    )
