"""Generate the dashboard's benchmark data from the machine-readable report.

The frontend used to hand-copy numbers from EVALUATION.md into ``data.ts`` (P2-16),
which silently drifts from the measured results. This module is the single,
repeatable transform ``benchmarks/report.json`` -> a typed ``ArchRow[]`` the
dashboard imports, so the numbers on the site are exactly the numbers measured.

    python -m opspilot_ai.evaluation.frontend  # reads report.json, writes TS

The emitted file carries an AUTO-GENERATED header; a test regenerates from a
fixture and asserts the transform, so divergence is caught rather than hand-waved.
"""

from __future__ import annotations

import json
from pathlib import Path

from opspilot_ai.evaluation.report import BenchmarkReport

_REPORT_PATH = Path("benchmarks/report.json")
_OUTPUT_PATH = Path("frontend/src/benchmark.generated.ts")

# Display metadata per architecture id (presentation only — never measured data).
_DISPLAY: dict[str, tuple[str, str, bool]] = {
    "v1": ("V1 · Deterministic", "no LLM · graph-walk RCA", False),
    "v1_log_rules": ("V1+ · Log rules", "no LLM · metrics + log signatures", False),
    "llm_single": ("LLM · single call", "one structured call · no tools/loop", False),
    "v2": ("V2 · Single agent", "LangChain · tool loop", False),
    "v3": ("V3 · Sequential", "fixed specialist pipeline", False),
    "v4": ("V4 · LangGraph", "parallel + critic", False),
    "router": ("Adaptive router", "V1 → escalate when unsure", True),
    "router4": ("Adaptive router (V4)", "V1 → escalate to V4", True),
}


def report_to_rows(report: BenchmarkReport) -> list[dict[str, object]]:
    """Map each architecture summary to the dashboard's ``ArchRow`` shape."""
    rows: list[dict[str, object]] = []
    for s in report.summaries:
        name, sub, router = _DISPLAY.get(s.architecture, (s.architecture, "", False))
        rows.append(
            {
                "id": s.architecture,
                "name": name,
                "sub": sub,
                "accuracy": round(s.accuracy * 100),
                "latencyMs": round(s.mean_latency_ms),
                "cost": round(s.total_cost_usd, 4),
                "router": router,
            }
        )
    return rows


def render_data_ts(report: BenchmarkReport) -> str:
    """Render the generated TypeScript module (an ``ArchRow[]`` export)."""
    rows = report_to_rows(report)
    body = ",\n".join(
        "  { "
        + ", ".join(
            f"{k}: {json.dumps(v)}" for k, v in r.items() if not (k == "router" and v is False)
        )
        + " }"
        for r in rows
    )
    return (
        "// AUTO-GENERATED from benchmarks/report.json by "
        "`python -m opspilot_ai.evaluation.frontend`.\n"
        "// Do not edit by hand — numbers must stay identical to the measured report.\n"
        "import type { ArchRow } from './data';\n\n"
        f"export const benchmark: ArchRow[] = [\n{body}\n];\n"
    )


def main() -> int:
    if not _REPORT_PATH.exists():
        print(f"no report at {_REPORT_PATH}; run `make bench ARCH=all` first")
        return 1
    report = BenchmarkReport.model_validate_json(_REPORT_PATH.read_text())
    _OUTPUT_PATH.write_text(render_data_ts(report))
    print(f"wrote {_OUTPUT_PATH} ({len(report.summaries)} architectures)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
