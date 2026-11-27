"""Verify that a service actually recovered after remediation.

Recovery is confirmed from fresh telemetry, not assumed from a successful
restart: the service must be healthy with a low error rate and acceptable
latency. If it isn't, the resolution reports failure (and the caller can
re-investigate).
"""

from __future__ import annotations

from opspilot_ai.architectures.base import TelemetrySource
from opspilot_ai.schemas.remediation import VerificationResult


class RecoveryVerifier:
    def __init__(
        self,
        telemetry: TelemetrySource,
        *,
        error_rate_threshold: float = 0.1,
        latency_threshold_s: float = 1.0,
    ) -> None:
        self._telemetry = telemetry
        self._error_threshold = error_rate_threshold
        self._latency_threshold = latency_threshold_s

    async def verify(self, service: str) -> VerificationResult:
        m = await self._telemetry.fetch_metrics(service)
        healthy = (
            m.error_rate <= self._error_threshold and m.avg_latency_s <= self._latency_threshold
        )
        if healthy:
            detail = (
                f"{service} recovered: error_rate={m.error_rate:.2f}, "
                f"avg_latency={m.avg_latency_s:.2f}s within thresholds"
            )
        else:
            detail = (
                f"{service} still unhealthy: error_rate={m.error_rate:.2f}, "
                f"avg_latency={m.avg_latency_s:.2f}s"
            )
        return VerificationResult(
            recovered=healthy,
            detail=detail,
            post_error_rate=m.error_rate,
            post_avg_latency_s=m.avg_latency_s,
        )
