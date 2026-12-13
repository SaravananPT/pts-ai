"""Phase 15 live-model PILOT: v4e vs v5e on 10 fixed dev cases (approved, ≤120 calls).

What this is: a small, real-LLM smoke evaluation to check that the evidence-
gated profile works end to end on a real model, and to measure cost, latency and
A2A overhead. What it is NOT: statistically conclusive. n=10 per architecture,
one repeat, so a single case moves accuracy by 10 points.

Integrity rules enforced here:
* Cases come from the DEV split only, never held-out. They are chosen by a fixed
  rule written before any result existed: the first case (by id) of each of the
  10 families.
* v4e and v5e get identical cases, model, prompts, evidence and validation. Only
  the transport differs (in-process vs A2A).
* Hard call budget per architecture. The run stops before a case whose worst
  case (``max_llm_calls`` = 6) could exceed it.
* Set ``OPSPILOT_LLM__MAX_RETRIES=0`` so recorded calls equal API requests.
* Graceful stop after 2 consecutive provider errors (quota). Errors are recorded,
  never scored as abstentions.
* Output goes to ``benchmarks/pilot_p15/``. Frozen and historical results are
  untouched.

    uv run python -m opspilot_ai.evaluation.pilot_p15 --arch v4e --budget 60
    uv run python -m opspilot_ai.evaluation.pilot_p15 --report
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from opspilot_ai.evaluation.devops_catalog import DevOpsCase
from opspilot_ai.evaluation.live_store import LiveResultStore
from opspilot_ai.evaluation.report import aggregate
from opspilot_ai.evaluation.runner import OutcomeStatus, ScenarioOutcome
from opspilot_ai.evaluation.split_catalog import build_split

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "benchmarks" / "pilot_p15"
STORE = OUT / "outcomes.jsonl"
WORST_CASE_CALLS = 6  # EVIDENCE profile max_llm_calls
ARCH_LABEL = {"v4e": "v4e_evidence_gated", "v5e": "v5e_evidence_gated"}


def select_cases() -> list[DevOpsCase]:
    """First dev case of each family, by id. Fixed rule; no result-based picking."""
    chosen: dict[str, DevOpsCase] = {}
    for case in sorted(build_split("dev"), key=lambda c: c.id):
        chosen.setdefault(case.incident_class, case)
    return list(chosen.values())


async def run_pilot(arch: str, budget: int) -> int:
    from opspilot_ai.architectures.langchain_model import LLMInvoker
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.__main__ import run_devops

    settings = get_settings()
    if settings.llm.max_retries != 0:
        print("refusing: set OPSPILOT_LLM__MAX_RETRIES=0 so calls are counted exactly")
        return 2
    invoker = LLMInvoker.from_settings(settings.llm)
    store = LiveResultStore(STORE)
    label = ARCH_LABEL[arch]
    spent = sum(o.llm_calls for o in store.for_arch(label))
    consecutive_errors = 0
    for case in select_cases():
        if store.is_done(label, case.id):
            continue
        if spent + WORST_CASE_CALLS > budget:
            print(f"budget stop: {spent} calls used, next case could need {WORST_CASE_CALLS}")
            break
        outcomes = await run_devops(arch, 1, 0, 0, invoker, [case], label="pilot_p15", store=store)
        o = outcomes[0]
        if o.status is OutcomeStatus.PROVIDER_ERROR:
            consecutive_errors += 1
            # Calls before the failure are unknown (Diagnosis never returned);
            # count the worst case against the budget to stay conservative.
            spent += WORST_CASE_CALLS
            if consecutive_errors >= 2:
                print("stopping: 2 consecutive provider errors (quota likely exhausted)")
                break
            continue
        consecutive_errors = 0
        spent += o.llm_calls
        if o.a2a_failures:
            # A failed delegation means the cell did not test v5e as specified
            # (it ran on reduced evidence). Stop instead of collecting such cells.
            print(f"stopping: {case.id} had {o.a2a_failures} A2A failure(s); fix the agents")
            break
        print(
            f"  {case.id} {case.incident_class:20s} verdict={o.verdict} "
            f"pred={o.predicted_service}/{o.predicted_fault} status={o.status.value} "
            f"calls={o.llm_calls} tok={o.tokens} {o.latency_s:.1f}s"
        )
    print(f"{label}: {spent} calls recorded (budget {budget})")
    return 0


def _cell(o: ScenarioOutcome) -> dict[str, Any]:
    return {
        "case": o.scenario_id,
        "family": o.incident_class,
        "expected": "healthy" if o.expected_healthy else f"{o.expected_service}/{o.expected_fault}",
        "verdict": o.verdict,
        "predicted": f"{o.predicted_service}/{o.predicted_fault}" if o.predicted_service else None,
        "status": o.status.value,
        "abstention_kind": o.abstention_kind,
        "false_positive": o.false_positive,
        "evidence_correct": o.evidence_correct,
        "evidence_grounded": o.evidence_grounded,
        "citation_valid": o.citation_valid,
        "confidence": round(o.predicted_confidence, 3),
        "model_confidence": o.model_confidence,
        "remediation_target": o.remediation_target,
        "llm_calls": o.llm_calls,
        "tokens": o.tokens,
        "cost_usd_list_price": round(o.cost_usd, 6),
        "latency_s": round(o.latency_s, 2),
        "a2a_calls": o.a2a_calls,
        "a2a_failures": o.a2a_failures,
        "a2a_overhead_s": round(o.a2a_overhead_s, 3),
    }


def write_report() -> dict[str, Any]:
    store = LiveResultStore(STORE)
    report: dict[str, Any] = {
        "kind": "LIVE real-LLM pilot (not statistically conclusive; n=10/arch, 1 repeat)",
        "cases": [c.id for c in select_cases()],
        "selection_rule": "first dev case (by id) of each of the 10 families",
        "architectures": {},
    }
    for label in sorted(store.architectures()):
        cells = store.for_arch(label)
        s = aggregate(label, cells, repeats=1).model_dump()
        keys = (
            "runs", "accuracy", "accuracy_ci", "fault_accuracy", "false_positives",
            "healthy_count", "coverage", "accuracy_when_answered", "abstention_breakdown",
            "evidence_correctness", "evidence_grounded_rate", "citation_validity",
            "unsafe_remediations_v2", "remediation_targets", "mean_latency_ms",
            "total_cost_usd", "mean_tokens", "mean_llm_calls", "known_accuracy",
            "unseen_accuracy", "ece", "brier",
        )  # fmt: skip
        summary = {k: s.get(k) for k in keys}
        summary["total_llm_calls"] = sum(o.llm_calls for o in cells)
        summary["total_tokens"] = sum(o.tokens for o in cells)
        lat = sorted(o.latency_s for o in cells)
        summary["p50_latency_s"] = round(lat[len(lat) // 2], 2) if lat else None
        summary["p95_latency_s"] = (
            round(lat[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))], 2) if lat else None
        )
        a2a = [o.a2a_overhead_s for o in cells if o.a2a_calls]
        summary["mean_a2a_overhead_s"] = round(sum(a2a) / len(a2a), 3) if a2a else None
        summary["a2a_failures"] = sum(o.a2a_failures for o in cells)
        report["architectures"][label] = {"summary": summary, "cells": [_cell(o) for o in cells]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n"
    )
    return report


def main() -> int:
    p = argparse.ArgumentParser(description="Phase 15 live pilot (v4e vs v5e)")
    p.add_argument("--arch", choices=sorted(ARCH_LABEL))
    p.add_argument("--budget", type=int, default=60, help="max LLM calls for this arch")
    p.add_argument("--report", action="store_true", help="aggregate stored cells")
    a = p.parse_args()
    if a.report:
        print(json.dumps(write_report(), indent=2, default=str)[:6000])
        return 0
    if not a.arch:
        p.error("--arch or --report required")
    return asyncio.run(run_pilot(a.arch, a.budget))


if __name__ == "__main__":
    raise SystemExit(main())
