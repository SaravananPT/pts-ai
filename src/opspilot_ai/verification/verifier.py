"""Verify that a service actually recovered after remediation.

Recovery is confirmed from *positive* fresh telemetry, never assumed from a
successful restart and never inferred from the mere absence of bad metrics
(P0-1). A service is "recovered" only when ALL hold:

* it is **reachable** (``ServiceMetrics.reachable``);
* it passes a **health check** (when the telemetry source exposes one);
* it has served a **minimum of fresh post-remediation requests** — zero traffic
  yields ``error_rate``/``latency`` of 0.0, which must *not* read as healthy;
* its error rate and latency are within thresholds.

Evaluation happens within a **bounded window**: the verifier may poll until the
service recovers or the window elapses, then reports the final result.
"""

from __future__ import annotations

import asyncio
import time

from opspilot_ai.architectures.base import TelemetrySource
from opspilot_ai.schemas.remediation import VerificationResult
from opspilot_ai.tools.telemetry import ServiceMetrics


class RecoveryVerifier:
    def __init__(
        self,
        telemetry: TelemetrySource,
        *,
        error_rate_threshold: float = 0.1,
        latency_threshold_s: float = 1.0,
        min_requests: int = 1,
        window_s: float = 0.0,
        poll_interval_s: float = 1.0,
    ) -> None:
        self._telemetry = telemetry
        self._error_threshold = error_rate_threshold
        self._latency_threshold = latency_threshold_s
        self._min_requests = min_requests
        self._window_s = window_s
        self._poll_interval_s = poll_interval_s

    async def capture_baseline(self, service: str) -> ServiceMetrics:
        """Snapshot a service's cumulative counters *before* remediation (P11-3),
        so recovery can be judged on genuinely fresh post-remediation traffic."""
        return await self._telemetry.fetch_metrics(service)

    async def verify(
        self, service: str, *, baseline: ServiceMetrics | None = None
    ) -> VerificationResult:
        """Poll until recovery is confirmed or the bounded window elapses.

        When ``baseline`` is given, "fresh" traffic and error rate are measured as
        a **delta** from that pre-remediation snapshot (P11-3) — cumulative
        counters from before the fix cannot stand in for fresh traffic."""
        deadline = time.monotonic() + self._window_s
        while True:
            result = await self._check(service, baseline)
            remaining = deadline - time.monotonic()
            if result.recovered or remaining <= 0:
                return result
            await asyncio.sleep(min(self._poll_interval_s, remaining))

    async def _check(
        self, service: str, baseline: ServiceMetrics | None
    ) -> VerificationResult:
        m = await self._telemetry.fetch_metrics(service)
        health_ok = await self._health_ok(service)

        # Fresh traffic + error rate as a delta from the pre-remediation baseline.
        if baseline is not None:
            req_delta = m.total_requests - baseline.total_requests
            err_delta = m.error_requests - baseline.error_requests
            fresh_requests = max(0, req_delta)
            delta_error_rate = err_delta / req_delta if req_delta > 0 else 0.0
        else:
            fresh_requests = m.total_requests
            delta_error_rate = m.error_rate

        fresh = fresh_requests >= self._min_requests
        within = delta_error_rate <= self._error_threshold and m.avg_latency_s <= (
            self._latency_threshold
        )
        recovered = bool(m.reachable and health_ok and fresh and within)

        if recovered:
            detail = (
                f"{service} recovered: reachable, health ok, {fresh_requests} fresh "
                f"request(s), error_rate={delta_error_rate:.2f}, "
                f"avg_latency={m.avg_latency_s:.2f}s within thresholds"
            )
        elif not m.reachable:
            detail = f"{service} not recovered: unreachable"
        elif not health_ok:
            detail = f"{service} not recovered: health check failed"
        elif not fresh:
            detail = (
                f"{service} not verified: insufficient FRESH traffic "
                f"({fresh_requests} < {self._min_requests} new requests since remediation) "
                f"— cannot confirm recovery"
            )
        else:
            detail = (
                f"{service} still unhealthy: error_rate={delta_error_rate:.2f}, "
                f"avg_latency={m.avg_latency_s:.2f}s"
            )

        return VerificationResult(
            recovered=recovered,
            detail=detail,
            reachable=m.reachable,
            health_ok=health_ok,
            sample_requests=fresh_requests,
            post_error_rate=delta_error_rate,
            post_avg_latency_s=m.avg_latency_s,
        )

    async def _health_ok(self, service: str) -> bool:
        """Call the telemetry source's health check if it has one.

        The DI seam (:class:`TelemetrySource`) only mandates ``fetch_metrics``;
        the real ``TelemetryTool`` also exposes ``health``. When no health check
        is available (e.g. a test fake), reachability + fresh traffic + thresholds
        carry the decision.
        """
        health = getattr(self._telemetry, "health", None)
        if health is None:
            return True
        try:
            result = await health(service)
        except Exception:
            return False
        return int(result.get("status_code", 0)) == 200
