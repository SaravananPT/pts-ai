"""The 10-service suite stays exactly as it was when first run."""

from __future__ import annotations

import asyncio
import json

from opspilot_ai.evaluation.heldout_v2 import evaluate, to_jsonl
from opspilot_ai.evaluation.ten_services import (
    DATA_PATH,
    REPORT_PATH,
    build_cases,
    ten_service_topology,
)


def test_committed_cases_and_report_are_reproducible() -> None:
    cases = build_cases()
    assert len(cases) == 75
    assert DATA_PATH.read_text() == to_jsonl(cases)
    report = asyncio.run(evaluate(cases, ten_service_topology()))
    assert json.loads(REPORT_PATH.read_text()) == report
