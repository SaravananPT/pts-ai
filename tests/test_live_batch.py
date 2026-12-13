"""Phase 15: live batch accounting with a fake model (no network)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from opspilot_ai.architectures.langchain_model import LLMInvoker
from opspilot_ai.evaluation import live_batch


class _Boom:
    async def ainvoke(self, _m: Any) -> Any:
        raise RuntimeError("provider down api_key=abc123")


def test_invoker_counts_failed_attempts_and_retries() -> None:
    inv = LLMInvoker(max_retries=2, retry_base_delay=0.001, retry_max_delay=0.001)
    with pytest.raises(RuntimeError):
        asyncio.run(inv.ainvoke(_Boom(), []))
    # RuntimeError is not transient, so 1 attempt; it still counts, as failed.
    assert inv.attempts == 1 and inv.failed_attempts == 1


def test_ledger_persists_and_sanitizes(tmp_path: Path) -> None:
    led = live_batch.Ledger(tmp_path / "l.json")
    led.add(4, 0)
    led.add(2, 2)
    again = live_batch.Ledger(tmp_path / "l.json").data
    assert again == {"attempts": 6, "failed_attempts": 2, "cases_started": 2}
    assert "abc123" not in live_batch._sanitize("bad api_key=abc123 token:xyz")


def test_refuses_without_zero_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    from opspilot_ai.config.settings import get_settings

    monkeypatch.setenv("OPSPILOT_LLM__MAX_RETRIES", "3")
    get_settings.cache_clear()
    try:
        assert asyncio.run(live_batch.run_batch(["v4e"], 10)) == 2
    finally:
        get_settings.cache_clear()
