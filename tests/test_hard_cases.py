"""The 100 hard cases stay exactly as they were when first run."""

from __future__ import annotations

import asyncio
import json

from opspilot_ai.evaluation.hard_cases import DATA_PATH, REPORT_PATH, build_cases
from opspilot_ai.evaluation.heldout_v2 import evaluate, to_jsonl
from opspilot_ai.evaluation.live_batch import cases_for
from opspilot_ai.tools.topology import default_topology


def test_committed_cases_and_report_are_reproducible() -> None:
    cases = build_cases()
    assert len(cases) == 100
    assert DATA_PATH.read_text() == to_jsonl(cases) == to_jsonl(cases_for("hard"))
    report = asyncio.run(evaluate(cases, default_topology()))
    assert json.loads(REPORT_PATH.read_text()) == report
