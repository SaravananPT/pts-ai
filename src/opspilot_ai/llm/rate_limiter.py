"""Minimal async rate limiter to respect provider free-tier quotas.

Enforces a minimum spacing between calls derived from a requests-per-minute
budget. This is intentionally simple (single-process, in-memory): it exists to
avoid tripping free-tier RPM limits during local development and benchmarking,
not to coordinate a distributed fleet.
"""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """Spacing-based limiter. ``requests_per_minute <= 0`` disables it."""

    def __init__(self, requests_per_minute: int) -> None:
        self._min_interval = 60.0 / requests_per_minute if requests_per_minute > 0 else 0.0
        self._lock = asyncio.Lock()
        self._last_call: float = 0.0

    @property
    def enabled(self) -> bool:
        return self._min_interval > 0.0

    async def acquire(self) -> None:
        """Block until the next call is allowed under the configured budget."""
        if not self.enabled:
            return
        async with self._lock:
            now = time.monotonic()
            wait_for = self._last_call + self._min_interval - now
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last_call = time.monotonic()
