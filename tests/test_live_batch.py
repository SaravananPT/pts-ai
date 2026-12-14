"""Phase 15: live batch accounting with a fake model (no network)."""

from __future__ import annotations

import asyncio
import json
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


def test_every_registry_architecture_has_a_unique_stored_name() -> None:
    """Resume keys on the stored name, so two architectures sharing a run
    directory must never share one (router_e vs router_e5 did)."""
    from opspilot_ai.architectures.registry import ARCHITECTURE_IDS, build_architecture
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
    from opspilot_ai.evaluation.live_batch import WORST_CASE
    from opspilot_ai.evaluation.split_catalog import build_split

    case = build_split("dev")[0]
    names = {}
    for arch_id in ARCHITECTURE_IDS:
        arch = build_architecture(arch_id, telemetry=FixtureTelemetry(case))
        names[arch_id] = arch.name
    assert len(set(names.values())) == len(names), names
    assert set(WORST_CASE) == set(ARCHITECTURE_IDS) - {"v1", "v1_log_rules"}


def test_mcnemar_exact_reference_values() -> None:
    from opspilot_ai.evaluation.live_analysis import mcnemar_exact, paired

    assert mcnemar_exact(0, 0) == 1.0
    # b=0, c=6: p = 2 * 0.5**6 = 0.03125
    assert abs(mcnemar_exact(0, 6) - 0.03125) < 1e-12
    assert abs(mcnemar_exact(6, 0) - 0.03125) < 1e-12
    # b=2, c=5: 2 * P(X<=2 | n=7) = 2 * (1+7+21)/128
    assert abs(mcnemar_exact(2, 5) - 2 * 29 / 128) < 1e-12
    a = {f"c{i}": "correct" for i in range(20)}
    b = dict(a) | {"c0": "incorrect", "c1": "abstained"}
    r = paired(a, b)
    assert (r["a_only_correct"], r["b_only_correct"], r["paired_cases"]) == (2, 0, 20)
    assert "NOT evidence of equivalence" in r["conclusion"]


def test_heldout_refuses_without_matching_freeze(tmp_path: Path) -> None:
    from opspilot_ai.evaluation.freeze import current_state, verify_freeze

    assert verify_freeze(tmp_path / "missing.json")
    m = tmp_path / "m.json"
    state = current_state()
    m.write_text(json.dumps(state))
    assert verify_freeze(m) == []
    state["files"][next(iter(state["files"]))] = "0" * 64
    m.write_text(json.dumps(state))
    assert any("changed" in p for p in verify_freeze(m))


def test_remote_a2a_attempts_are_counted_and_campaign_ledger_persists(tmp_path: Path) -> None:
    from types import SimpleNamespace

    diag = SimpleNamespace(
        spans=[
            {"name": "agent.llm", "llm_attempts": 1, "llm_failed": 0},
            {"name": "agent.llm", "llm_attempts": 2, "llm_failed": 1},
            {"name": "a2a.rpc", "llm_attempts": 99},  # not an agent.llm span: ignored
        ]
    )
    assert live_batch.remote_attempts(diag) == (3, 1)
    assert live_batch.remote_attempts(SimpleNamespace()) == (0, 0)
    led = live_batch.CampaignLedger(tmp_path / "c.json")
    led.add("dev_run2", 5, 1)
    led.add("heldout_run1", 2, 0)
    again = live_batch.CampaignLedger(tmp_path / "c.json")
    assert again.data["total_attempts"] == 7 and again.data["total_failed"] == 1
    assert again.today() == 7
    assert again.data["by_run"]["dev_run2"] == {"attempts": 5, "failed": 1}
