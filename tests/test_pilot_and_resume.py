"""Phase 15: resume keying fix and pilot case selection (deterministic, no LLM)."""

from __future__ import annotations

from pathlib import Path

from opspilot_ai.evaluation.__main__ import run_devops
from opspilot_ai.evaluation.live_store import LiveResultStore
from opspilot_ai.evaluation.pilot_p15 import select_cases
from opspilot_ai.evaluation.split_catalog import build_split


async def test_resume_skips_cells_by_architecture_label(tmp_path: Path) -> None:
    """CLI id 'v1' has label 'v1_deterministic'. The second run must skip every
    stored cell. Before the fix it re-ran all of them, which costs money live."""
    cases = build_split("dev")[:3]
    store = LiveResultStore(tmp_path / "o.jsonl")
    first = await run_devops("v1", 1, 0, 0, None, cases, label="t", store=store)
    assert len(first) == 3
    assert {o.architecture for o in first} == {"v1_deterministic"}
    again = await run_devops("v1", 1, 0, 0, None, cases, label="t", store=store)
    assert again == []
    assert len(LiveResultStore(tmp_path / "o.jsonl")) == 3


def test_pilot_cases_follow_fixed_rule() -> None:
    cases = select_cases()
    assert len(cases) == 10
    assert len({c.incident_class for c in cases}) == 10  # one per family
    dev_ids = {c.id for c in build_split("dev")}
    assert all(c.id in dev_ids for c in cases)  # never held-out
    for c in cases:  # first by id within its family
        family = sorted(
            (d for d in build_split("dev") if d.incident_class == c.incident_class),
            key=lambda d: d.id,
        )
        assert family[0].id == c.id
    families = {c.incident_class for c in cases}
    assert {
        "healthy",
        "known",
        "unseen",
        "multi-cause",
        "conflicting-evidence",
        "missing-telemetry",
    } <= families
