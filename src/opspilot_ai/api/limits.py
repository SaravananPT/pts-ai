"""API rate limiting and backpressure (Phase 15).

* **Per-identity token bucket.** The identity is the API role (operator /
  approver) or, when auth is off, the client address. ``rate_per_minute``
  tokens refill continuously, up to ``burst``. An empty bucket gives **429**
  with ``Retry-After``, the seconds until one token refills.
* **Concurrency cap** on expensive endpoints (diagnosis can mean several LLM
  calls). Excess requests get **429** at once rather than queueing without
  bound, so latency stays bounded and the LLM's own RPM limiter is not flooded.
* **Request-size limit.** Bodies over ``max_body_bytes`` get **413**, via
  Content-Length. A body-carrying request without Content-Length (chunked) gets
  **411**, so the limit cannot be bypassed by streaming.

Scope: **process-local**. Several API replicas would each enforce their own
limits, so the effective limit would scale with the replica count. A shared
limiter (e.g. a store with atomic increments) is the multi-replica design;
it is not built here because the deployment is a single local process.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(
        self, rate_per_minute: float, burst: int, *, clock: object = time.monotonic
    ) -> None:
        self._rate = rate_per_minute / 60.0
        self._burst = float(burst)
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def try_acquire(self, identity: str) -> tuple[bool, int]:
        """(allowed, retry_after_seconds)."""
        now = self._clock()  # type: ignore[operator]
        with self._lock:
            b = self._buckets.get(identity)
            if b is None:
                b = self._buckets[identity] = _Bucket(self._burst, now)
            b.tokens = min(self._burst, b.tokens + (now - b.updated) * self._rate)
            b.updated = now
            if b.tokens >= 1.0:
                b.tokens -= 1.0
                return True, 0
            wait = (1.0 - b.tokens) / self._rate if self._rate > 0 else 60.0
            return False, max(1, math.ceil(wait))


class ConcurrencyGate:
    """Non-blocking cap on in-flight requests."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._in_flight = 0
        self._lock = threading.Lock()

    def try_enter(self) -> bool:
        with self._lock:
            if self._in_flight >= self._limit:
                return False
            self._in_flight += 1
            return True

    def leave(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)

    @property
    def in_flight(self) -> int:
        return self._in_flight
