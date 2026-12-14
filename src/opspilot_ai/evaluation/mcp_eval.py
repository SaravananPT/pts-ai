"""MCP integration evaluation (Phase 15). Deterministic, no LLM.

Correctness: V1 and V1+ run on every dev and held-out case twice, once with
direct Python telemetry and once with every read going over the MCP protocol
(MCP client → JSON-RPC → MCP server → the same fixture). The diagnoses must be
identical: the same service, fault, confidence and abstention. Any difference
means the MCP path changes the agent's evidence.

Overhead: per-tool-call latency over MCP (in-memory transport, so it is
protocol and serialization cost, not network) vs the direct call. Timing varies
by machine, so only correctness is a CI assertion.

    uv run python -m opspilot_ai.evaluation.mcp_eval
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import SPLITS, build_split
from opspilot_ai.mcp_server import build_mcp_server
from opspilot_ai.schemas.incident import Diagnosis, Incident
from opspilot_ai.tools.mcp_telemetry import mcp_telemetry
from opspilot_ai.tools.topology import default_topology

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "benchmarks" / "phase15" / "mcp_eval.json"
TOPO = default_topology()
ARCHS = {"v1": V1Deterministic, "v1_log_rules": V1PlusLogRules}


def _sig(d: Diagnosis) -> tuple[Any, ...]:
    top = d.top_hypothesis
    return (
        top.service if top else None,
        top.fault_type if top else None,
        round(top.confidence, 6) if top else None,
        len(d.hypotheses),
        d.status.value,
    )


async def _one(case: DevOpsCase, arch: str) -> dict[str, Any]:
    inc = Incident(incident_id=case.id, description=case.symptom_description())
    t0 = time.perf_counter()
    direct = await ARCHS[arch](FixtureTelemetry(case), TOPO).investigate(inc)
    direct_s = time.perf_counter() - t0
    async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(case))) as src:
        t0 = time.perf_counter()
        via = await ARCHS[arch](src, TOPO).investigate(inc)
        mcp_s = time.perf_counter() - t0
        calls = sum(s.calls for s in src.stats.values())
        lat = [x for s in src.stats.values() for x in s.latencies_s]
        errors = sum(s.errors for s in src.stats.values())
    return {
        "identical": _sig(direct) == _sig(via),
        "direct_s": direct_s,
        "mcp_s": mcp_s,
        "mcp_calls": calls,
        "mcp_errors": errors,
        "lat": lat,
    }


async def evaluate() -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "deterministic MCP-vs-direct evaluation (no LLM)",
        "transport": "in-memory MCP transport (full JSON-RPC; no network)",
        "results": {},
    }
    for split in SPLITS:
        for arch in ARCHS:
            rows = [await _one(c, arch) for c in build_split(split)]
            lat = sorted(x for r in rows for x in r["lat"])
            out["results"][f"{split}/{arch}"] = {
                "cases": len(rows),
                "identical_diagnoses": sum(r["identical"] for r in rows),
                "mcp_tool_calls": sum(r["mcp_calls"] for r in rows),
                "mcp_tool_errors": sum(r["mcp_errors"] for r in rows),
                "per_call_ms_p50": round(1000 * lat[len(lat) // 2], 3),
                "per_call_ms_p95": round(1000 * lat[int(0.95 * (len(lat) - 1))], 3),
                "per_diagnosis_ms_direct_mean": round(
                    1000 * statistics.mean(r["direct_s"] for r in rows), 3
                ),
                "per_diagnosis_ms_mcp_mean": round(
                    1000 * statistics.mean(r["mcp_s"] for r in rows), 3
                ),
            }
    return out


_DETERMINISTIC = ("cases", "identical_diagnoses", "mcp_tool_calls", "mcp_tool_errors")


def main() -> int:
    """``--check`` (CI): deterministic fields must match the committed results and
    every diagnosis must be identical. Timings are machine-dependent, so they
    are reported, never gated."""
    import sys

    result = asyncio.run(evaluate())
    if "--check" in sys.argv:
        committed = json.loads(RESULTS.read_text())["results"]
        drift = [
            k
            for k, v in result["results"].items()
            if {f: v[f] for f in _DETERMINISTIC}
            != {f: committed.get(k, {}).get(f) for f in _DETERMINISTIC}
            or v["identical_diagnoses"] != v["cases"]
        ]
        print("OK: mcp_eval reproduces" if not drift else f"FAIL: mcp_eval drift in {drift}")
        return 1 if drift else 0
    RESULTS.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, indent=1))
    bad = [k for k, v in result["results"].items() if v["identical_diagnoses"] != v["cases"]]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
