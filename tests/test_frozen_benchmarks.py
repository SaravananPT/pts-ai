"""Regression protection for historical benchmark results (Phase 15, G5).

The frozen snapshot is the evidence behind docs/PRODUCTION_RESULTS.md. These
tests make sure (1) the file is byte-identical to what was recorded, (2) the
published headline table is exactly reproducible from it, and (3) the offline
deterministic baselines still reproduce their historical numbers on the
unchanged historical suites. Offline, no API keys.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.challenge_catalog import build_challenge_suite
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry, build_catalog
from opspilot_ai.evaluation.production_catalog import build_production_suite
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.topology import default_topology

FROZEN = Path(__file__).resolve().parents[1] / "benchmarks" / "frozen"


def _manifest() -> dict[str, Any]:
    return json.loads((FROZEN / "MANIFEST.json").read_text())


def _rows(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FROZEN / name).read_text().splitlines() if line]


def test_frozen_snapshots_are_byte_identical() -> None:
    for snap in _manifest()["snapshots"]:
        digest = hashlib.sha256((FROZEN / snap["file"]).read_bytes()).hexdigest()
        assert digest == snap["sha256"], f"{snap['file']} was modified"


def test_frozen_cell_counts_match_manifest() -> None:
    snap = _manifest()["snapshots"][0]
    counts: dict[str, int] = defaultdict(int)
    for row in _rows(snap["file"]):
        counts[row["architecture"]] += 1
    assert dict(counts) == snap["cells"]


# The headline table in docs/PRODUCTION_RESULTS.md, as published:
# arch -> (overall %, known %, unseen %, healthy FP count, evidence-correct %)
PUBLISHED = {
    "v1_deterministic": (66, 73, 47, 0, 100),
    "v1_log_rules": (79, 96, 47, 0, 100),
    "llm_single": (68, 81, 47, 1, 72),
    "v3_sequential": (53, 73, 35, 4, 77),
    "v4_langgraph": (68, 77, 71, 4, 79),
}


def _pct(num: int, den: int) -> int:
    return round(100 * num / den) if den else 0


def test_published_production_table_reproduces_from_frozen_snapshot() -> None:
    by_arch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in _rows("production_live_2026-12-01.jsonl"):
        by_arch[row["architecture"]].append(row)

    def ok(r: dict[str, Any]) -> bool:
        return bool(r["service_correct"] and r["fault_correct"])

    for arch, expected in PUBLISHED.items():
        rows = by_arch[arch]
        fault = [r for r in rows if not r["expected_healthy"]]
        known = [r for r in fault if r["known"]]
        unseen = [r for r in fault if not r["known"]]
        healthy = [r for r in rows if r["expected_healthy"]]
        predicted = [r for r in fault if r["predicted_service"] is not None]
        got = (
            _pct(sum(map(ok, rows)), len(rows)),
            _pct(sum(map(ok, known)), len(known)),
            _pct(sum(map(ok, unseen)), len(unseen)),
            sum(r["false_positive"] for r in healthy),
            _pct(sum(r["evidence_correct"] for r in predicted), len(predicted)),
        )
        assert got == expected, f"{arch}: {got} != published {expected}"


async def _score_offline(arch_cls: Any, cases: list[DevOpsCase]) -> int:
    topo = default_topology()
    correct = 0
    for case in cases:
        arch = arch_cls(FixtureTelemetry(case), topo)
        diag = await arch.investigate(
            Incident(incident_id=case.id, description=case.symptom_description())
        )
        correct += score_diagnosis(case, diag).correct
    return correct


@pytest.mark.parametrize(
    ("arch_cls", "suite", "expected"),
    [
        (V1Deterministic, "production", 31),  # 66% of 47
        (V1PlusLogRules, "production", 37),  # 79% of 47
        (V1Deterministic, "devops", 79),
        (V1PlusLogRules, "devops", 100),
        (V1Deterministic, "challenge", 8),
        (V1PlusLogRules, "challenge", 8),
    ],
)
async def test_offline_deterministic_baselines_reproduce_history(
    arch_cls: Any, suite: str, expected: int
) -> None:
    cases = {
        "production": build_production_suite,
        "devops": build_catalog,
        "challenge": build_challenge_suite,
    }[suite]()
    assert await _score_offline(arch_cls, cases) == expected
