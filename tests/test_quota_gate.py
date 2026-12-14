"""Global quota gate: limits hold across instances, processes, restarts and the
Pacific-day boundary; the invoker counts and never retries quota errors."""

from __future__ import annotations

import asyncio
import multiprocessing as mp
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.llm.quota_gate import DailyQuotaExhaustedError, QuotaGate, pacific_day

PT = ZoneInfo("America/Los_Angeles")


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _pt(y: int, m: int, d: int, hh: int, mm: int = 0) -> float:
    return datetime(y, m, d, hh, mm, tzinfo=PT).timestamp()


def test_min_interval_and_rpm_and_tpm(tmp_path: Path) -> None:
    clk = Clock(_pt(2026, 12, 15, 9))
    g = QuotaGate(tmp_path / "q.db", min_interval_s=5, rpm=3, input_tpm=1000, clock=clk)
    row, wait = g._try_reserve(0)
    assert row and wait == 0
    assert g._try_reserve(0) == (None, 5.0)  # min interval
    clk.t += 5
    assert g._try_reserve(0)[0]
    clk.t += 5
    r3 = g._try_reserve(0)[0]
    assert r3
    clk.t += 5  # 3 attempts in the last 60 s -> wait until the oldest leaves
    _, wait = g._try_reserve(0)
    assert wait == pytest.approx(45.0)
    g.record(r3, ok=True, in_tokens=900)
    clk.t += 46  # rpm window clear, but 900 tokens in window + 200 est > 1000
    _, wait = g._try_reserve(200)
    assert wait > 0


def test_daily_cap_is_shared_across_instances_and_resets_at_pacific_midnight(
    tmp_path: Path,
) -> None:
    clk = Clock(_pt(2026, 12, 15, 23, 50))
    db = tmp_path / "q.db"
    a = QuotaGate(db, min_interval_s=0, rpm=100, daily_cap=3, source="orchestrator", clock=clk)
    b = QuotaGate(db, min_interval_s=0, rpm=100, daily_cap=3, source="agent", clock=clk)
    assert a._try_reserve(0)[0] and b._try_reserve(0)[0] and a._try_reserve(0)[0]
    with pytest.raises(DailyQuotaExhaustedError):
        b._try_reserve(0)
    assert QuotaGate(db, daily_cap=3, clock=clk).remaining_today() == 0  # survives restart
    clk.t = _pt(2026, 12, 16, 0, 1)  # new Pacific day
    assert b._try_reserve(0)[0]
    s = a.summary()["by_pacific_day"]
    assert s["2026-12-15"]["orchestrator"]["attempts"] == 2  # type: ignore[index]
    assert s["2026-12-15"]["agent"]["attempts"] == 1  # type: ignore[index]


def test_pacific_day_handles_daylight_saving() -> None:
    # 07:30 UTC is 23:30 PST in winter (previous day) but 00:30 PDT in summer.
    winter = datetime(2026, 12, 15, 7, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    summer = datetime(2026, 7, 15, 7, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    assert pacific_day(winter) == "2026-12-14"
    assert pacific_day(summer) == "2026-07-15"


def _worker(db: str, n: int, q: Any) -> None:
    g = QuotaGate(db, min_interval_s=0, rpm=10_000, daily_cap=25)
    got = 0
    for _ in range(n):
        try:
            if g._try_reserve(0)[0]:
                got += 1
        except DailyQuotaExhaustedError:
            break
    q.put(got)


def test_daily_cap_holds_under_a_multi_process_race(tmp_path: Path) -> None:
    db = str(tmp_path / "q.db")
    QuotaGate(db)
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    procs = [ctx.Process(target=_worker, args=(db, 10, q)) for _ in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    total = sum(q.get(timeout=5) for _ in procs)
    assert total == 25  # 60 attempted, exactly the cap reserved


class _Model:
    def __init__(self, errors: list[BaseException]) -> None:
        self.errors = errors
        self.calls = 0

    async def ainvoke(self, _messages: Any) -> Any:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)

        from types import SimpleNamespace

        return SimpleNamespace(usage_metadata={"input_tokens": 120, "output_tokens": 30})


def _gate(tmp_path: Path) -> QuotaGate:
    return QuotaGate(tmp_path / "q.db", min_interval_s=0, rpm=100, daily_cap=50)


def test_invoker_retries_transient_errors_and_counts_every_attempt(tmp_path: Path) -> None:
    from litellm.exceptions import ServiceUnavailableError

    gate = _gate(tmp_path)
    inv = LLMInvoker(max_retries=2, retry_base_delay=0.01, retry_max_delay=0.02, quota_gate=gate)
    model = _Model([ServiceUnavailableError("503", "gemini", "m")])
    asyncio.run(inv.ainvoke(model, []))
    assert (model.calls, inv.attempts, inv.failed_attempts) == (2, 2, 1)
    day = next(iter(gate.summary()["by_pacific_day"].values()))  # type: ignore[union-attr]
    assert day["orchestrator"]["attempts"] == 2 and day["orchestrator"]["failed"] == 1
    assert day["orchestrator"]["in_tokens"] == 120


def test_invoker_never_retries_429_or_exhausted_daily_cap_under_the_gate(tmp_path: Path) -> None:
    from litellm.exceptions import RateLimitError

    gate = _gate(tmp_path)
    inv = LLMInvoker(max_retries=2, retry_base_delay=0.01, quota_gate=gate)
    model = _Model([RateLimitError("429 RESOURCE_EXHAUSTED", "gemini", "m")])
    with pytest.raises(RateLimitError):
        asyncio.run(inv.ainvoke(model, []))
    assert model.calls == 1 and inv.attempts == 1
    full = QuotaGate(tmp_path / "full.db", min_interval_s=0, rpm=100, daily_cap=1)
    inv2 = LLMInvoker(max_retries=2, retry_base_delay=0.01, quota_gate=full)
    asyncio.run(inv2.ainvoke(_Model([]), []))
    with pytest.raises(DailyQuotaExhaustedError):
        asyncio.run(inv2.ainvoke(_Model([]), []))
    assert inv2.attempts == 1  # the refused call never reached the provider


def _open_gate(db: str, q: Any) -> None:
    try:
        QuotaGate(db)._try_reserve(0)
        q.put("ok")
    except Exception as exc:  # pragma: no cover - reported to the parent
        q.put(f"{type(exc).__name__}: {exc}")


def test_many_processes_can_open_a_fresh_gate_simultaneously(tmp_path: Path) -> None:
    """Regression: agents starting together hit 'database is locked' on WAL setup."""
    db = str(tmp_path / "fresh.db")
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    procs = [ctx.Process(target=_open_gate, args=(db, q)) for _ in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    assert sorted(q.get(timeout=5) for _ in procs) == ["ok"] * 6
