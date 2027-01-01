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
from typing import Any

from opspilot_ai.evaluation.report import BenchmarkReport

_REPORT_PATH = Path("benchmarks/report.json")
_OUTPUT_PATH = Path("frontend/src/benchmark.generated.ts")
_HELDOUT_REPORT_PATH = Path("benchmarks/live/heldout_run1/report.json")
_OFFLINE_EVAL_PATH = Path("benchmarks/phase15/offline_eval.json")
_HELDOUT_OUTPUT_PATH = Path("frontend/src/heldout.generated.ts")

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


# Held-out display names, keyed by the ids used in the live campaign report.
_HELDOUT_DISPLAY: dict[str, tuple[str, str]] = {
    "evidence_router": ("PTS AI, final version", "free rules → one AI call → agent team"),
    "v1_log_rules": ("Simple rules (V1+)", "no AI"),
    "v4e_evidence_gated": ("Agent team + evidence check (V4e)", "used inside the final version"),
    "llm_single": ("One AI call", "no tools, no agents"),
    "v2_single_agent": ("One agent with tools (V2)", "no evidence check"),
    "v4_langgraph": ("Agent team (V4)", "no evidence check"),
    "v1": ("Basic rules (V1)", "no AI, metrics only"),
    "v3_sequential": ("Agents in a fixed order (V3)", "no evidence check"),
    "v5_a2a": ("Agent team as separate services (V5)", "V4 over the A2A protocol"),
    "v5e_evidence_gated": ("V5 + evidence check (V5e)", "V4e over the A2A protocol"),
    "evidence_router_a2a": ("Final version, using V5e", "agents run as separate services"),
    "adaptive_router": ("Old router, using V2", "V1 first, then V2"),
    "adaptive_router_v4": ("Old router, using V4", "V1 first, then V4"),
    "multi_tier_router": ("Old router, 3 levels", "V1, then V3, then V4"),
}

# Shown by default on the page; the other rows are variants of these.
_HELDOUT_MAIN = (
    "evidence_router",
    "v1_log_rules",
    "v4e_evidence_gated",
    "llm_single",
    "v2_single_agent",
    "v4_langgraph",
)


def heldout_rows(live: dict[str, Any], offline: dict[str, Any]) -> list[dict[str, object]]:
    """Held-out split: live LLM architectures plus the deterministic baselines."""
    found: list[tuple[str, dict[str, Any], int, float]] = []
    for arch in ("v1", "v1_log_rules"):
        s = offline["deterministic_baselines"][f"heldout/{arch}"]
        found.append((arch, s, int(s["runs"]), float(s["accuracy"])))
    for arch, entry in live["architectures"].items():
        # End-to-end success: an operational failure counts as a wrong answer.
        n = int(entry["attempted_cases"])
        found.append((arch, entry["summary"], n, float(entry["end_to_end_success"])))
    rows: list[dict[str, object]] = []
    for arch, s, n, accuracy in found:
        name, sub = _HELDOUT_DISPLAY.get(arch, (arch, ""))
        rows.append(
            {
                "id": arch,
                "name": name,
                "sub": sub,
                "correct": round(accuracy * n),
                "cases": n,
                "ciLow": round(s["accuracy_ci"][0] * 100, 1),
                "ciHigh": round(s["accuracy_ci"][1] * 100, 1),
                "falseAlarms": s["false_positives"],
                "healthyCases": s["healthy_count"],
                "llmCalls": round(s.get("mean_llm_calls", 0.0), 2),
                "costPerCase": round(s.get("total_cost_usd", 0.0) / n, 5),
                "router": arch == "evidence_router",
                "main": arch in _HELDOUT_MAIN,
            }
        )
    return sorted(rows, key=lambda r: (-int(str(r["correct"])), float(str(r["llmCalls"]))))


def render_heldout_ts(live: dict[str, Any], offline: dict[str, Any]) -> str:
    """Render the held-out results as a typed ``HeldoutRow[]`` module."""
    body = ",\n".join(
        "  { " + ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in r.items()) + " }"
        for r in heldout_rows(live, offline)
    )
    return (
        f"// AUTO-GENERATED from {_HELDOUT_REPORT_PATH} and {_OFFLINE_EVAL_PATH} by\n"
        "// `python -m opspilot_ai.evaluation.frontend`. Do not edit by hand.\n"
        "import type { HeldoutRow } from './data';\n\n"
        f"export const heldout: HeldoutRow[] = [\n{body}\n];\n"
    )


def main() -> int:
    if _HELDOUT_REPORT_PATH.exists():
        live = json.loads(_HELDOUT_REPORT_PATH.read_text())
        offline = json.loads(_OFFLINE_EVAL_PATH.read_text())
        _HELDOUT_OUTPUT_PATH.write_text(render_heldout_ts(live, offline))
        print(f"wrote {_HELDOUT_OUTPUT_PATH}")
    if not _REPORT_PATH.exists():
        print(f"no report at {_REPORT_PATH}; run `make bench ARCH=all` first")
        return 1
    report = BenchmarkReport.model_validate_json(_REPORT_PATH.read_text())
    _OUTPUT_PATH.write_text(render_data_ts(report))
    print(f"wrote {_OUTPUT_PATH} ({len(report.summaries)} architectures)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
