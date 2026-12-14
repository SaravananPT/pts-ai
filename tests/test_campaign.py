"""Scheduler behaviour of the live campaign, verified offline (no provider calls)."""

from __future__ import annotations

import fcntl
import plistlib
from pathlib import Path
from typing import Any

import pytest

from opspilot_ai.evaluation import campaign as c


@pytest.fixture()
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    for name in ("LOCK", "PAUSED", "STOP", "COMPLETE", "PROGRESS_JSON", "PROGRESS_MD"):
        monkeypatch.setattr(c, name, tmp_path / getattr(c, name).name)
    monkeypatch.setattr(c, "LIVE", tmp_path)
    monkeypatch.setattr(c, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(c, "QUOTA_DB", tmp_path / "quota.db")
    monkeypatch.setattr(c, "PLIST", tmp_path / "agent.plist")
    calls: dict[str, Any] = {"run": [], "disabled": 0, "finalized": 0}
    monkeypatch.setattr(c, "disable_schedule", lambda: calls.__setitem__("disabled", 1))
    monkeypatch.setattr(c, "finalize", lambda: calls.__setitem__("finalized", 1))
    monkeypatch.setattr(c, "write_progress", lambda **_: {})
    monkeypatch.setattr(c, "_network_ok", lambda: True)
    monkeypatch.setattr("opspilot_ai.evaluation.freeze.verify_freeze", lambda: [])
    return calls


def test_lock_prevents_overlapping_ticks(live: dict[str, Any]) -> None:
    with c._lock() as first:
        assert first
        with c._lock() as second:
            assert not second  # a second holder is refused, not queued
    with c._lock() as again:
        assert again  # released on exit


def test_lock_is_released_when_the_holder_dies(live: dict[str, Any]) -> None:
    fh = c.LOCK.open("w")
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fh.close()  # closing the descriptor (as process death does) frees the lock
    with c._lock() as got:
        assert got


def test_paused_and_complete_do_not_run(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(c, "step_progress", lambda s: pytest.fail("must not inspect steps"))
    c.PAUSED.write_text("x")
    assert c.tick() == 0
    c.PAUSED.unlink()
    c.COMPLETE.write_text("x")
    assert c.tick() == 0 and live["disabled"] == 1


def test_freeze_mismatch_blocks_every_live_call(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("opspilot_ai.evaluation.freeze.verify_freeze", lambda: ["files:x changed"])
    monkeypatch.setattr(c, "step_progress", lambda s: pytest.fail("must not run"))
    assert c.tick() == 1


def _fake_progress(done: set[str]) -> Any:
    def prog(step: c.Step) -> dict[str, Any]:
        complete = step.key in done
        return {
            "step": step.key,
            "complete": complete,
            "architectures": {a: {"remaining": 0 if complete else 54} for a in step.archs},
            "remaining_expected_calls": 0,
        }

    return prog


def test_spent_daily_budget_waits_for_the_reset(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from opspilot_ai.llm.quota_gate import QuotaGate

    gate = QuotaGate(c.QUOTA_DB, min_interval_s=0, rpm=10_000, daily_cap=c.DAILY_CAP)
    for _ in range(c.DAILY_CAP - 3):  # 3 left < worst case of the next step
        gate._try_reserve(0)
    monkeypatch.setattr(c, "step_progress", _fake_progress(set()))

    async def no_run(*a: Any, **k: Any) -> int:
        raise AssertionError("must not start a step without budget")

    monkeypatch.setattr("opspilot_ai.evaluation.live_batch.run_batch", no_run)
    assert c.tick() == 0


def test_tick_resumes_steps_in_order_and_disables_itself_when_done(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    done: set[str] = {c.PLAN[0].key}
    monkeypatch.setattr(c, "step_progress", _fake_progress(done))
    monkeypatch.setattr(c, "_agents", _no_agents)
    ran: list[str] = []

    async def fake_run(archs: list[str], budget: int, **kw: Any) -> int:
        step = next(s for s in c.PLAN if list(s.archs) == archs and s.run == kw["run"])
        assert kw["stop_file"] == c.STOP and budget > 0
        ran.append(step.key)
        done.add(step.key)
        return 0

    monkeypatch.setattr("opspilot_ai.evaluation.live_batch.run_batch", fake_run)
    assert c.tick() == 0
    assert ran == [s.key for s in c.PLAN[1:]]  # skipped the finished step, kept the order
    assert c.COMPLETE.exists() and live["finalized"] == 1 and live["disabled"] == 1


def test_interrupted_step_resumes_next_tick_and_stop_flag_halts(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(c, "step_progress", _fake_progress(set()))
    monkeypatch.setattr(c, "_agents", _no_agents)
    calls: list[str] = []

    async def partial(archs: list[str], budget: int, **kw: Any) -> int:
        calls.append(",".join(archs))
        c.STOP.write_text("stop")  # e.g. `make campaign-stop` mid-run
        return 0

    monkeypatch.setattr("opspilot_ai.evaluation.live_batch.run_batch", partial)
    assert c.tick() == 0
    assert len(calls) == 1 and not c.COMPLETE.exists()
    assert c.tick() == 0  # the next tick clears STOP and resumes the same step
    assert calls == [calls[0], calls[0]]


class _no_agents:  # noqa: N801 - stands in for the context-manager function
    def __init__(self, env: dict[str, str]) -> None:
        assert env["OPSPILOT_LLM__QUOTA_DB"].endswith("quota.db")
        assert env["OPSPILOT_LLM__QUOTA_DAILY_CAP"] == "480"
        assert env["OPSPILOT_LLM__QUOTA_RPM"] == "12"
        assert env["OPSPILOT_LLM__QUOTA_MIN_INTERVAL_S"] == "5"

    def __enter__(self) -> list[Any]:
        return []

    def __exit__(self, *exc: object) -> None:
        return None


def test_plist_schedules_hourly_tick_and_carries_no_secrets() -> None:
    d = c.plist_dict("/opt/bin/uv")
    raw = plistlib.dumps(d).decode()
    assert d["StartCalendarInterval"] == {"Minute": 45}
    assert d["ProgramArguments"][-3:] == ["-m", "opspilot_ai.evaluation.campaign", "tick"]
    assert d["RunAtLoad"] is False
    for secret_marker in ("AIza", "API_KEY", "JWT", "SECRET", "TOKEN", "OPSPILOT_"):
        assert secret_marker not in raw  # the plist only names the program and PATH


def test_plan_has_budgets_and_heldout_last() -> None:
    assert c.PLAN[-1].split == "heldout"
    assert all(s.split == "dev" for s in c.PLAN[:-1])
    # Sum of per-step worst cases (9,774) exceeds the approved 9,714; the hard
    # ceiling on actual attempts enforces the approval.
    assert sum(s.budget for s in c.PLAN) == 9774
    assert c.APPROVED_CEILING == 9714


def test_tick_refuses_past_the_approved_ceiling(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(c, "step_progress", _fake_progress(set()))
    monkeypatch.setattr(c, "APPROVED_CEILING", 3)  # nothing used yet, but 3 < worst case 6

    async def no_run(*a: Any, **k: Any) -> int:
        raise AssertionError("must not run past the ceiling")

    monkeypatch.setattr("opspilot_ai.evaluation.live_batch.run_batch", no_run)
    assert c.tick() == 1
