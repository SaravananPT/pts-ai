"""Cross-container A2A smoke test (run after `make a2a-up`).

Proves the two independently-running A2A specialist containers are reachable over
the real protocol: discover each Agent Card, then delegate a task to BOTH
concurrently and print the structured findings. Uses the configured Gemini key
(the agents make one real LLM call each) — a tiny, bounded cost (2 calls).

    make a2a-up && make a2a-smoke && make a2a-down
"""

from __future__ import annotations

import asyncio

from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.specialists import SpecialistRequest
from opspilot_ai.config.settings import get_settings


async def main() -> int:
    a2a = get_settings().a2a
    key = a2a.api_key.get_secret_value() if a2a.api_key is not None else None
    telemetry = A2ASpecialistClient(a2a.telemetry_url, api_key=key)
    dependency = A2ASpecialistClient(a2a.dependency_url, api_key=key)

    print("== discovery ==")
    print("telemetry :", await telemetry.discover())
    print("dependency:", await dependency.discover())

    req = SpecialistRequest(
        incident_id="SMOKE-1",
        metrics_block="- payment-service: error_rate=1.00, avg_latency=0.05s\n"
        "- order-service: error_rate=0.60\n- api-gateway: error_rate=0.60",
        logs_block="payment-service: returning 500 on every request",
        topology_str="api-gateway->[order-service]; order-service->[payment-service]",
    )
    print("\n== concurrent delegation over A2A ==")
    (t_res, t_stats), (d_res, d_stats) = await asyncio.gather(
        telemetry.send(req, context_id="a2a-SMOKE-1"),
        dependency.send(req, context_id="a2a-SMOKE-1"),
    )
    print(f"telemetry  ({t_stats.latency_s * 1000:.0f} ms): {t_res.finding}")
    print(f"dependency ({d_stats.latency_s * 1000:.0f} ms): {d_res.finding}")
    print("\nOK — cross-container A2A communication verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
