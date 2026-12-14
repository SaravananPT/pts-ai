"""Attribute the cost of A2A delegation: V5e path vs V4e path, same work.

V4e and V5e differ ONLY in how the two specialist analyses run: in-process
(V4e) vs A2A delegation to two containers (V5e). RCA, critic and evidence gate
are identical code. So this measures exactly that difference: for each dev
case it runs the same ``run_specialist`` with the same offline model

  * in-process, both roles in parallel (the V4e path), and
  * over A2A to the real containers, both roles in parallel, with JWT and the
    registry's client settings (the V5e path),

and reports the per-phase breakdown from the new spans. The model is LiteLLM's
offline mock on both sides (``a2a/mock.py``), so inference is ~0 and every
remaining millisecond is distributed-system cost. Live model latency is NOT
measured here, and no API calls are made.

    export OPSPILOT_A2A__JWT_SECRET=$(openssl rand -hex 32)
    OPSPILOT_LLM__PROVIDER=mock A2A_AGENT_RPM=0 make a2a-up
    uv run python scripts/a2a_latency_breakdown.py --cases 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from opspilot_ai.a2a.auth import audience_for
from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.mock import build_offline_model
from opspilot_ai.a2a.specialists import (
    ROLE_DEPENDENCY,
    ROLE_TELEMETRY,
    SpecialistRequest,
    run_specialist,
)
from opspilot_ai.architectures.investigation_core import (
    PROFILE_EVIDENCE,
    collect_initial_evidence,
    topology_str,
)
from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.config.settings import get_settings
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.tools.topology import default_topology

OUT = Path(__file__).resolve().parents[1] / "benchmarks" / "phase15" / "a2a_latency_breakdown.json"
SKILLS = {ROLE_TELEMETRY: "analyze_telemetry", ROLE_DEPENDENCY: "analyze_dependencies"}


def _ms(values: list[float]) -> dict[str, float]:
    v = sorted(values)

    def q(p: float) -> float:
        return round(v[min(len(v) - 1, int(p * (len(v) - 1) + 0.5))] * 1000, 2)

    return {"p50": q(0.5), "p95": q(0.95), "mean": round(statistics.mean(v) * 1000, 2)}


async def run(n: int) -> dict[str, Any]:
    s = get_settings()
    a2a = s.a2a
    if a2a.jwt_secret is None:
        raise SystemExit("set OPSPILOT_A2A__JWT_SECRET (same value as the containers)")
    jwt = a2a.jwt_secret.get_secret_value()
    urls = {ROLE_TELEMETRY: a2a.telemetry_url, ROLE_DEPENDENCY: a2a.dependency_url}
    clients = {
        r: A2ASpecialistClient(
            urls[r],
            expected_identity=audience_for(r),
            skill=SKILLS[r],
            jwt_secret=jwt,
            jwt_issuer=a2a.jwt_issuer,
            request_timeout=a2a.request_timeout_seconds,
            max_retries=0,
        )
        for r in (ROLE_TELEMETRY, ROLE_DEPENDENCY)
    }
    invoker = LLMInvoker()  # no rate limit: inference is offline
    models = {r: build_offline_model(r) for r in clients}
    topo = default_topology()
    local_wall: list[float] = []
    a2a_wall: list[float] = []
    phases: dict[str, list[float]] = {}
    payload_bytes: list[int] = []
    failures = 0
    for case in build_split("dev")[:n]:
        metrics, logs, _, _ = await collect_initial_evidence(
            FixtureTelemetry(case), topo, with_ids=True
        )
        req = SpecialistRequest(
            incident_id=f"INC-{case.id}",
            metrics_block=metrics,
            logs_block=logs,
            topology_str=topology_str(topo),
            profile=PROFILE_EVIDENCE,
            trace_id=f"breakdown-{case.id}",
        )
        payload_bytes.append(len(req.model_dump_json().encode()))
        # V4e path: in-process, parallel.
        t0 = time.perf_counter()
        await asyncio.gather(*(run_specialist(r, req, invoker, models[r]) for r in clients))
        local_wall.append(time.perf_counter() - t0)
        # V5e path: A2A, parallel.
        t0 = time.perf_counter()
        results = await asyncio.gather(
            *(c.send(req, context_id=f"a2a-INC-{case.id}") for c in clients.values()),
            return_exceptions=True,
        )
        a2a_wall.append(time.perf_counter() - t0)
        for res in results:
            if isinstance(res, BaseException):
                failures += 1
                continue
            result, st = res
            for k, v in {
                "round_trip": st.latency_s,
                "discovery": st.discovery_s,
                "client_setup": st.setup_s,
                "rpc": st.last_rpc_s,
                "agent_server": result.server_s,
                "agent_inference": result.inference_s,
                "agent_rate_wait": result.rate_wait_s,
                "transport": max(0.0, st.last_rpc_s - result.server_s),
            }.items():
                phases.setdefault(k, []).append(v)
    extra = [b - a for a, b in zip(local_wall, a2a_wall, strict=True)]
    report = {
        "kind": "offline: LiteLLM mock model both paths; real containers, JWT, Docker network",
        "cases": n,
        "delegations": 2 * n,
        "a2a_failures": failures,
        "request_payload_bytes": {
            "p50": sorted(payload_bytes)[len(payload_bytes) // 2],
            "max": max(payload_bytes),
        },
        "per_investigation_wall_ms": {
            "v4e_path_in_process": _ms(local_wall),
            "v5e_path_a2a": _ms(a2a_wall),
            "a2a_extra": _ms(extra),
        },
        "per_delegation_phase_ms": {k: _ms(v) for k, v in phases.items()},
        "definitions": {
            "round_trip": "client send() start to result (what legacy a2a_overhead_s sums)",
            "discovery": "unauthenticated Agent Card GET + identity/origin check",
            "client_setup": "A2A SDK client construction",
            "rpc": "message/send SSE stream for the successful attempt",
            "agent_server": "agent executor start to result ready",
            "transport": "rpc - agent_server: network, JSON-RPC/SSE (de)serialization, "
            "agent HTTP stack, JWT verify + replay-store write",
        },
    }
    OUT.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", type=int, default=20)
    print(json.dumps(asyncio.run(run(p.parse_args().cases)), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
