"""A2A container soak test — reliability evaluation for the V5 specialists (Phase 15, G3).

Drives N sequential and C-concurrent A2A tasks over real TCP against the running
specialist containers and reports task completion, transport failures, and
P50/P95 latency as JSON. Run the containers in offline mock mode
(``OPSPILOT_LLM__PROVIDER=mock``) so this costs nothing and makes no network calls:

    uv run python scripts/a2a_soak.py --sequential 100 --concurrent 20 \
        --out benchmarks/phase15/a2a_soak.json

Container health (restarts, OOM kills, peak memory) is collected separately from
Docker by ``make a2a-soak`` because it is outside this process.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.specialists import SpecialistRequest
from opspilot_ai.config.settings import get_settings


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


async def _one(client: A2ASpecialistClient, i: int) -> tuple[bool, float, str]:
    req = SpecialistRequest(
        incident_id=f"INC-soak-{i:05d}",
        metrics_block="- payment-service: error_rate=0.80, avg_latency=0.10s",
        logs_block="payment-service:\nwrite failed: No space left on device",
        topology_str="api-gateway->[order-service]; order-service->[payment-service]",
    )
    t0 = time.perf_counter()
    try:
        result, _ = await client.send(req, context_id=f"a2a-INC-soak-{i:05d}")
        ok = bool(result.finding)
        return ok, time.perf_counter() - t0, "" if ok else "empty finding"
    except Exception as exc:  # recorded, never hidden
        return False, time.perf_counter() - t0, type(exc).__name__


async def soak(urls: list[str], sequential: int, concurrent: int) -> dict[str, object]:
    a2a = get_settings().a2a
    key = a2a.api_key.get_secret_value() if a2a.api_key else None
    report: dict[str, object] = {}
    for url in urls:
        client = A2ASpecialistClient(url, api_key=key, request_timeout=30, max_retries=0)
        results: list[tuple[bool, float, str]] = []
        for i in range(sequential):
            results.append(await _one(client, i))
        batch = await asyncio.gather(*(_one(client, 10_000 + i) for i in range(concurrent)))
        results.extend(batch)
        lat = [r[1] * 1000 for r in results if r[0]]
        errors: dict[str, int] = {}
        for ok, _, err in results:
            if not ok:
                errors[err] = errors.get(err, 0) + 1
        report[url] = {
            "tasks": len(results),
            "completed": sum(r[0] for r in results),
            "completion_rate": round(sum(r[0] for r in results) / len(results), 4),
            "errors": errors,
            "p50_ms": round(_pct(lat, 0.50), 1),
            "p95_ms": round(_pct(lat, 0.95), 1),
            "mean_ms": round(statistics.mean(lat), 1) if lat else 0.0,
        }
    return report


def main() -> int:
    p = argparse.ArgumentParser(description="A2A specialist soak test")
    p.add_argument(
        "--url",
        action="append",
        default=None,
        help="specialist base URL (repeatable); default = both configured agents",
    )
    p.add_argument("--sequential", type=int, default=100)
    p.add_argument("--concurrent", type=int, default=20)
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()
    a2a = get_settings().a2a
    urls = args.url or [a2a.telemetry_url, a2a.dependency_url]
    report = asyncio.run(soak(urls, args.sequential, args.concurrent))
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
    ok = all(r["completion_rate"] == 1.0 for r in report.values())  # type: ignore[index]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
