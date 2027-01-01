"""P11-13: the generated dashboard data is imported by the frontend and stays
consistent with the machine-readable benchmark report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opspilot_ai.evaluation import demo_data
from opspilot_ai.evaluation.frontend import render_data_ts, render_heldout_ts
from opspilot_ai.evaluation.report import BenchmarkReport

_ROOT = Path(__file__).resolve().parents[1]
_GENERATED = _ROOT / "frontend" / "src" / "benchmark.generated.ts"
_DATA_TS = _ROOT / "frontend" / "src" / "data.ts"
_REPORT = _ROOT / "benchmarks" / "report.json"


def test_frontend_imports_generated_data() -> None:
    # data.ts must actually import the generated module and use it as the CURRENT
    # offline-fixture dataset (P11-13).
    text = _DATA_TS.read_text()
    assert "./benchmark.generated" in text
    assert "offlineFixtureRows" in text  # generated rows back the offline-fixture set


def test_frontend_keeps_benchmark_datasets_separate() -> None:
    # P12-6: the incomparable datasets must NOT be merged into one table. The old
    # merge built a single `architectures` array by id-overriding curated rows with
    # generated ones — that pattern must be gone, replaced by labeled sets.
    text = _DATA_TS.read_text()
    assert "benchmarkSets" in text
    assert "export const architectures" not in text  # no merged single table
    for status in ("historical", "current", "pending"):
        assert status in text


def test_generated_file_exists_and_is_auto_generated() -> None:
    assert _GENERATED.exists(), "run `make frontend-data`"
    assert "AUTO-GENERATED" in _GENERATED.read_text()


def test_generated_matches_report() -> None:
    # Published dashboard data must equal regenerating from report.json (no drift).
    # report.json is gitignored (reproducible via `make bench`), so this check runs
    # only when one is present; it SKIPS explicitly (never a silent pass) otherwise.
    if not _REPORT.exists():
        pytest.skip("no benchmarks/report.json checked out; run `make bench ARCH=all SUITE=devops`")
    report = BenchmarkReport.model_validate_json(_REPORT.read_text())
    assert _GENERATED.read_text() == render_data_ts(report), (
        "frontend/src/benchmark.generated.ts drifted from benchmarks/report.json; "
        "run `make frontend-data`"
    )


def test_heldout_matches_committed_reports() -> None:
    # Both inputs are versioned, so this drift check always runs (never skips).
    live = json.loads((_ROOT / "benchmarks/live/heldout_run1/report.json").read_text())
    offline = json.loads((_ROOT / "benchmarks/phase15/offline_eval.json").read_text())
    generated = _ROOT / "frontend" / "src" / "heldout.generated.ts"
    assert generated.read_text() == render_heldout_ts(live, offline), (
        "heldout.generated.ts drifted from the held-out reports; run `make frontend-data`"
    )
    assert "./heldout.generated" in _DATA_TS.read_text()


def test_demo_replays_recorded_results() -> None:
    cases = demo_data.build(_ROOT)
    assert {c["id"] for c in cases} == set(demo_data.CASES)
    assert any(not c["correct"] for c in cases)  # the demo must not hide misses
    generated = _ROOT / "frontend" / "src" / "demo.generated.ts"
    assert generated.read_text() == demo_data.render(_ROOT), (
        "demo.generated.ts drifted; run `python -m opspilot_ai.evaluation.demo_data`"
    )
