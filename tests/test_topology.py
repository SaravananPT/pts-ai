"""Tests for the service topology."""

from __future__ import annotations

from opspilot_ai.tools.topology import default_topology


def test_names_and_endpoints() -> None:
    topo = default_topology()
    assert topo.names() == ["api-gateway", "order-service", "payment-service"]
    assert topo.endpoints()["payment-service"].endswith(":8082")


def test_entry_services_is_gateway() -> None:
    assert default_topology().entry_services() == ["api-gateway"]


def test_host_override() -> None:
    topo = default_topology(host="sim")
    assert topo.get("order-service").url == "http://sim:8081"


def test_default_topology_port_offset() -> None:
    from opspilot_ai.tools.topology import default_topology

    assert default_topology(port_offset=0).endpoints()["api-gateway"] == "http://localhost:8080"
    eps = default_topology(port_offset=100).endpoints()
    assert eps == {
        "api-gateway": "http://localhost:8180",
        "order-service": "http://localhost:8181",
        "payment-service": "http://localhost:8182",
    }
