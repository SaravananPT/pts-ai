"""Unit tests for the async rate limiter."""

from __future__ import annotations

import time

from opspilot_ai.llm.rate_limiter import RateLimiter


def test_disabled_when_zero_rpm() -> None:
    assert RateLimiter(0).enabled is False


def test_enabled_when_positive_rpm() -> None:
    assert RateLimiter(60).enabled is True


async def test_acquire_noop_when_disabled() -> None:
    limiter = RateLimiter(0)
    start = time.monotonic()
    await limiter.acquire()
    assert time.monotonic() - start < 0.05


async def test_acquire_spaces_calls() -> None:
    # 600 RPM -> 0.1s minimum spacing.
    limiter = RateLimiter(600)
    await limiter.acquire()  # first call is immediate
    start = time.monotonic()
    await limiter.acquire()  # second must wait ~0.1s
    elapsed = time.monotonic() - start
    assert elapsed >= 0.08
