"""All three sets of 100 hard cases stay exactly as they were when first run."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from opspilot_ai.evaluation import hard_cases, hard_cases_v2, hard_cases_v3
from opspilot_ai.evaluation.heldout_v2 import evaluate, to_jsonl
from opspilot_ai.evaluation.live_batch import cases_for
from opspilot_ai.tools.topology import default_topology


@pytest.mark.parametrize(
    ("suite", "split"), [(hard_cases, "hard"), (hard_cases_v2, "hard2"), (hard_cases_v3, "hard3")]
)
def test_committed_cases_and_report_are_reproducible(suite: Any, split: str) -> None:
    cases = suite.build_cases()
    assert len(cases) == 100
    assert suite.DATA_PATH.read_text() == to_jsonl(cases) == to_jsonl(cases_for(split))
    report = asyncio.run(evaluate(cases, default_topology()))
    assert json.loads(suite.REPORT_PATH.read_text()) == report


def test_the_second_set_shares_no_log_line_with_the_first() -> None:
    def lines(suite: Any) -> set[str]:
        failures = {x for group in suite._LOGS.values() for logs in group.values() for x in logs}
        return failures | set(suite._MISLEADING) | set(suite._SCARY_BUT_FINE)

    assert not lines(hard_cases) & lines(hard_cases_v2)
