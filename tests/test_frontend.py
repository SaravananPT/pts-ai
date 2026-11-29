"""P11-13: the generated dashboard data is imported by the frontend and stays
consistent with the machine-readable benchmark report."""

from __future__ import annotations

from pathlib import Path

from opspilot_ai.evaluation.frontend import render_data_ts
from opspilot_ai.evaluation.report import BenchmarkReport

_ROOT = Path(__file__).resolve().parents[1]
_GENERATED = _ROOT / "frontend" / "src" / "benchmark.generated.ts"
_DATA_TS = _ROOT / "frontend" / "src" / "data.ts"
_REPORT = _ROOT / "benchmarks" / "report.json"


def test_frontend_imports_generated_data() -> None:
    # data.ts must actually import the generated module (not ignore it).
    text = _DATA_TS.read_text()
    assert "./benchmark.generated" in text
    assert "measured" in text  # generated rows are merged into `architectures`


def test_generated_file_exists_and_is_auto_generated() -> None:
    assert _GENERATED.exists(), "run `make frontend-data`"
    assert "AUTO-GENERATED" in _GENERATED.read_text()


def test_generated_matches_report() -> None:
    # Published dashboard data must equal regenerating from report.json (no drift).
    if not _REPORT.exists():
        return  # no report checked out; skip the drift check
    report = BenchmarkReport.model_validate_json(_REPORT.read_text())
    assert _GENERATED.read_text() == render_data_ts(report)
