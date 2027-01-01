"""Drive the simulation: health checks, incident injection, traffic, reporting.

Usage::

    python simulation/scenarios/run_scenario.py --smoke
    python simulation/scenarios/run_scenario.py --scenario payment-latency-cascade

This is a Phase-2 operator tool to *create and observe* incidents. In later
phases the OpsPilot agents consume the same telemetry to *diagnose* them.
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import yaml

SCENARIOS_DIR = Path(__file__).parent
_BASE_PORTS = {"api-gateway": 8080, "order-service": 8081, "payment-service": 8082}
SERVICE_PORTS = dict(_BASE_PORTS)  # shifted by --port-offset (Makefile: SIM_PORT_OFFSET)


def base_url(service: str) -> str:
    return f"http://localhost:{SERVICE_PORTS[service]}"


def wait_healthy(timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    pending = set(SERVICE_PORTS)
    while time.time() < deadline and pending:
        for service in list(pending):
            try:
                r = httpx.get(f"{base_url(service)}/health", timeout=2.0)
                if r.status_code == 200:
                    pending.discard(service)
            except httpx.HTTPError:
                pass
        if pending:
            time.sleep(1.0)
    if pending:
        print(f"!! services not healthy: {', '.join(sorted(pending))}", file=sys.stderr)
        return False
    print("✓ all services healthy")
    return True


def inject(service: str, fault: dict[str, Any]) -> None:
    r = httpx.post(f"{base_url(service)}/_control/fault", json=fault, timeout=5.0)
    r.raise_for_status()
    print(f"  injected into {service}: {fault}")


def clear(service: str) -> None:
    httpx.delete(f"{base_url(service)}/_control/fault", timeout=5.0)


def clear_all() -> None:
    for service in SERVICE_PORTS:
        clear(service)


def _one_request(target: str, path: str) -> tuple[int, float]:
    start = time.perf_counter()
    try:
        r = httpx.post(f"{base_url(target)}{path}", json={}, timeout=15.0)
        return r.status_code, (time.perf_counter() - start) * 1000
    except httpx.HTTPError:
        return 0, (time.perf_counter() - start) * 1000


def drive(target: str, path: str, requests: int) -> list[tuple[int, float]]:
    with ThreadPoolExecutor(max_workers=min(requests, 10)) as pool:
        return list(pool.map(lambda _: _one_request(target, path), range(requests)))


def _summarize(results: list[tuple[int, float]]) -> None:
    by_status: dict[int, int] = {}
    for status, _ in results:
        by_status[status] = by_status.get(status, 0) + 1
    latencies = sorted(lat for _, lat in results)
    p50 = latencies[len(latencies) // 2]
    print("  outcomes:", {f"{s or 'conn_err'}": c for s, c in sorted(by_status.items())})
    print(f"  latency: p50={p50:.0f}ms max={latencies[-1]:.0f}ms")


def run_traffic(seconds: float, rps: float = 1.0) -> int:
    """Steady background checkouts, standing in for organic user traffic so a
    post-remediation recovery check has FRESH requests to judge (it refuses to
    claim recovery without them). Faults are left untouched."""
    deadline = time.time() + seconds
    codes: dict[str, int] = {}
    while time.time() < deadline:
        code, _ = _one_request("api-gateway", "/checkout")
        codes[str(code)] = codes.get(str(code), 0) + 1
        time.sleep(max(0.0, 1.0 / rps))
    print(f"traffic: {codes}")
    return 0


def run_smoke() -> int:
    if not wait_healthy():
        return 1
    print("\n== smoke: healthy checkout ==")
    results = drive("api-gateway", "/checkout", 5)
    _summarize(results)
    ok = all(status == 200 for status, _ in results)
    print("✓ chain healthy" if ok else "!! unexpected non-200 in smoke")
    return 0 if ok else 1


def run_scenario(scenario_id: str, *, keep_fault: bool = False) -> int:
    path = SCENARIOS_DIR / f"{scenario_id}.yaml"
    if not path.exists():
        print(f"!! no scenario file: {path}", file=sys.stderr)
        return 1
    spec = yaml.safe_load(path.read_text())

    if not wait_healthy():
        return 1

    print(f"\n== scenario: {spec['id']} ({spec['difficulty']}) ==")
    print(f"   {spec['title']}")

    clear_all()  # start clean
    print("\n-- injecting fault(s) --")
    for step in spec["inject"]:
        inject(step["service"], step["fault"])

    drive_spec = spec["drive"]
    print(
        f"\n-- driving {drive_spec['requests']} requests at "
        f"{drive_spec['target']}{drive_spec['path']} --"
    )
    results = drive(drive_spec["target"], drive_spec["path"], drive_spec["requests"])
    _summarize(results)

    if keep_fault:
        print("\n-- fault(s) LEFT ACTIVE (--keep-fault): a remediation must clear them --")
    else:
        print("\n-- clearing fault(s) --")
        clear_all()

    rc = spec["expected_root_cause"]
    print("\n== ground-truth root cause (answer key) ==")
    print(f"   service: {rc['service']}  fault: {rc['fault_type']}")
    print(f"   {rc['explanation'].strip()}")
    print("\nInspect the telemetry the agents will use:")
    print("   docker compose -f simulation/docker-compose.yml logs --tail=40")
    print(f"   curl -s localhost:{SERVICE_PORTS['payment-service']}/metrics | grep sim_")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Drive the OpsPilot simulation.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--smoke", action="store_true", help="healthy end-to-end check")
    group.add_argument("--scenario", metavar="ID", help="scenario id (file stem in scenarios/)")
    group.add_argument(
        "--traffic", type=float, metavar="SECONDS", help="1 req/s background checkout traffic"
    )
    parser.add_argument("--port-offset", type=int, default=0, help="host-port offset (default 0)")
    parser.add_argument(
        "--keep-fault",
        action="store_true",
        help="leave the injected fault active (remediation demo: a restart clears it)",
    )
    args = parser.parse_args()
    SERVICE_PORTS.update({k: v + args.port_offset for k, v in _BASE_PORTS.items()})
    try:
        if args.traffic is not None:
            return run_traffic(args.traffic)
        return (
            run_smoke() if args.smoke else run_scenario(args.scenario, keep_fault=args.keep_fault)
        )
    finally:
        if args.scenario and not args.keep_fault:
            clear_all()  # never leave an injected fault behind


if __name__ == "__main__":
    raise SystemExit(main())
