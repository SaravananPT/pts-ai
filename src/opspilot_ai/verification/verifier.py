"""Verify that a service actually recovered after remediation.

Recovery is confirmed from *positive* fresh telemetry, never assumed from a
successful restart and never inferred from the mere absence of bad metrics
(P0-1). A service is "recovered" only when ALL hold:

* it is **reachable** (``ServiceMetrics.reachable``);
* it passes a **health check** (when the telemetry source exposes one);
* it has served a **minimum of fresh post-remediation requests** — zero traffic
  yields ``error_rate``/``latency`` of 0.0, which must *not* read as healthy;
* its error rate and **fresh** latency are within thresholds.

Fresh error rate and latency are measured as a **delta** from a pre-remediation
baseline, and the verifier is **counter-reset-aware** (P12-1): the safe
remediation is a container restart, which zeroes the cumulative Prometheus
counters — so when the current counter is below the baseline, the post-restart
counters themselves are the fresh window, not a negative delta. Latency with no
fresh completed request is reported as *unmeasured* (``None``), never 0.0.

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

    async def capture_baselines(self, services: list[str]) -> dict[str, ServiceMetrics]:
        """Baselines for every service whose post-remediation state will be checked."""
        return {s: await self._telemetry.fetch_metrics(s) for s in services}

    async def verify(
        self,
        service: str,
        *,
        baseline: ServiceMetrics | None = None,
        watch: dict[str, ServiceMetrics] | None = None,
    ) -> VerificationResult:
        """Poll until recovery is confirmed or the bounded window elapses.

        When ``baseline`` is given, "fresh" traffic and error rate are measured as
        a **delta** from that pre-remediation snapshot (P11-3) — cumulative
        counters from before the fix cannot stand in for fresh traffic."""
        deadline = time.monotonic() + self._window_s
        # Dependants: first judged on the delta from BEFORE the remediation. That
        # delta also holds requests that failed DURING the restart (in flight, or
        # sent while it was down) - the remediation's own disruption - so a
        # dependant flagged that way is re-judged on a sliding window from then on
        # and cleared ONLY by positive evidence: fresh, clean traffic. Silence
        # never clears it. (Found in the live browser demo: a recovered system
        # reported "partial" because restart-time errors were counted forever.)
        windows: dict[str, ServiceMetrics] | None = None
        partial: VerificationResult | None = None
        while True:
            result = await self._check(service, baseline)
            if result.recovered and watch:
                if partial is None:
                    checked = await self._system_check(result, service, watch)
                else:
                    checked = await self._recheck(result, partial, windows or {})
                if checked.recovered:
                    return checked
                if partial is None or windows is None:
                    windows = await self.capture_baselines(checked.still_impaired)
                else:  # slide only the windows that showed fresh, still-bad traffic
                    for s in checked.still_impaired:
                        r = await self._check(s, windows[s])
                        if r.sample_requests >= self._min_requests or not r.reachable:
                            windows[s] = await self._telemetry.fetch_metrics(s)
                partial = checked
                result = checked
            remaining = deadline - time.monotonic()
            if result.recovered or remaining <= 0:
                return result
            await asyncio.sleep(min(self._poll_interval_s, remaining))

    async def _recheck(
        self,
        target: VerificationResult,
        partial: VerificationResult,
        windows: dict[str, ServiceMetrics],
    ) -> VerificationResult:
        """Re-judge dependants flagged impaired: cleared only by fresh, clean
        traffic since their window started; otherwise still impaired."""
        impaired: list[str] = []
        for other in partial.still_impaired:
            base = windows.get(other)
            r = await self._check(other, base)
            clean = r.reachable and r.sample_requests >= self._min_requests and r.recovered
            if not clean:
                impaired.append(other)
        if not impaired:
            return target.model_copy(
                update={
                    "detail": f"{target.detail}; dependants recovered on fresh traffic "
                    "after transient restart-time errors"
                }
            )
        return target.model_copy(
            update={
                "recovered": False,
                "outcome": "partial",
                "still_impaired": impaired,
                "detail": f"{target.detail}; PARTIAL: still impaired: {', '.join(impaired)}",
            }
        )

    async def _system_check(
        self, target: VerificationResult, service: str, watch: dict[str, ServiceMetrics]
    ) -> VerificationResult:
        """The restarted service recovered. Is the SYSTEM recovered? (Phase 15)

        A watched service counts as still impaired only on positive evidence:
        unreachable, or fresh traffic over the thresholds. A service with no fresh
        traffic is unknown, and is not counted either way."""
        impaired: list[str] = []
        for other, base in watch.items():
            if other == service:
                continue
            r = await self._check(other, base)
            if not r.reachable or (
                r.sample_requests >= self._min_requests and r.outcome == "not_recovered"
            ):
                impaired.append(other)
        if not impaired:
            return target
        return target.model_copy(
            update={
                "recovered": False,
                "outcome": "partial",
                "still_impaired": impaired,
                "detail": f"{target.detail}; PARTIAL: still impaired: {', '.join(impaired)}",
            }
        )

    async def _check(self, service: str, baseline: ServiceMetrics | None) -> VerificationResult:
        m = await self._telemetry.fetch_metrics(service)
        health_ok = await self._health_ok(service)

        fresh_requests, delta_error_rate, fresh_latency_s = self._fresh_window(m, baseline)

        fresh = fresh_requests >= self._min_requests
        # When no fresh request completed, latency is *unmeasured* (None), not 0.0;
        # it then cannot satisfy the threshold on its own — recovery hinges on
        # fresh traffic existing first.
        latency_ok = fresh_latency_s is not None and fresh_latency_s <= self._latency_threshold
        within = delta_error_rate <= self._error_threshold and latency_ok
        recovered = bool(m.reachable and health_ok and fresh and within)
        reported_latency = fresh_latency_s if fresh_latency_s is not None else m.avg_latency_s

        if recovered:
            detail = (
                f"{service} recovered: reachable, health ok, {fresh_requests} fresh "
                f"request(s), error_rate={delta_error_rate:.2f}, "
                f"fresh_latency={reported_latency:.2f}s within thresholds"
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
                f"fresh_latency={reported_latency:.2f}s"
            )

        if recovered:
            outcome = "recovered"
        elif m.reachable and health_ok and not fresh:
            outcome = "unverified"
        else:
            outcome = "not_recovered"
        return VerificationResult(
            outcome=outcome,
            recovered=recovered,
            detail=detail,
            reachable=m.reachable,
            health_ok=health_ok,
            sample_requests=fresh_requests,
            post_error_rate=delta_error_rate,
            post_avg_latency_s=reported_latency,
        )

    def _fresh_window(
        self, m: ServiceMetrics, baseline: ServiceMetrics | None
    ) -> tuple[int, float, float | None]:
        """Measure fresh post-remediation traffic, error rate and latency (P12-1).

        Returns ``(fresh_requests, error_rate, fresh_latency_s)`` where
        ``fresh_latency_s`` is ``None`` when no fresh request completed (so the
        latency is *unmeasured*, never silently 0.0).

        Reset-aware: our safe remediation is a container **restart**, which zeroes
        the cumulative Prometheus counters. When the current counter is *below* the
        baseline a reset happened, so the post-restart counters themselves ARE the
        fresh window (do not subtract the pre-restart baseline, which would yield a
        negative delta and wrongly read as "no fresh traffic")."""
        latency: float | None
        if baseline is None:
            latency = m.avg_latency_s if m.total_requests else None
            return m.total_requests, m.error_rate, latency

        counters_reset = m.total_requests < baseline.total_requests
        if counters_reset:
            # A restart zeroed the counters; the post-restart counters ARE fresh, so
            # the current cumulative average is itself the fresh-traffic latency.
            fresh_requests = m.total_requests
            error_rate = m.error_rate
            count = m.latency_count
            if count > 0:
                latency = m.latency_sum_s / count
            else:
                latency = m.avg_latency_s if fresh_requests else None
            return fresh_requests, error_rate, latency

        req_delta = m.total_requests - baseline.total_requests
        err_delta = m.error_requests - baseline.error_requests
        fresh_requests = max(0, req_delta)
        error_rate = err_delta / req_delta if req_delta > 0 else 0.0
        count_delta = m.latency_count - baseline.latency_count
        sum_delta = m.latency_sum_s - baseline.latency_sum_s
        if count_delta > 0:
            latency = sum_delta / count_delta
        elif fresh_requests > 0:
            # Histogram not exposed by this telemetry source; fall back to the
            # reported average, which is the only latency signal available.
            latency = m.avg_latency_s
        else:
            latency = None
        return fresh_requests, error_rate, latency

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
