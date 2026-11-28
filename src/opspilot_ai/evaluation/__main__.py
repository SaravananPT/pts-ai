"""Run the benchmark: ``python -m opspilot_ai.evaluation [--architecture v1]``.

For each scenario: restart the stack (fresh metrics), inject the fault, drive
traffic, run the architecture, and score the diagnosis against ground truth.
V1 makes no LLM calls, so this run is free.
"""

from __future__ import annotations

import argparse
import asyncio
from uuid import uuid4

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.evaluation.harness import SimHarness
from opspilot_ai.evaluation.runner import (
    OutcomeStatus,
    ScenarioOutcome,
    error_outcome,
    score_diagnosis,
)
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.schemas.incident import Incident


async def run(architecture: str, repeats: int = 1) -> list[ScenarioOutcome]:
    arch = build_architecture(architecture)
    harness = SimHarness()
    scenarios = load_scenarios()
    outcomes: list[ScenarioOutcome] = []

    # A unique id per benchmark run; combined with a per-cell counter it yields a
    # distinct, anonymized incident id for every cell. That id is also the V4
    # checkpoint thread_id, so repeated trials never resume a prior cell's state
    # (P1-11) — and it leaks nothing about the root cause (P1-9).
    run_id = uuid4().hex[:8]
    counter = 0

    for rep in range(repeats):
        for scenario in scenarios:
            counter += 1
            incident_id = f"INC-{run_id}-{counter:03d}"
            tag = f" (run {rep + 1}/{repeats})" if repeats > 1 else ""
            print(f"\n▶ {scenario.id} ({scenario.difficulty}) [{incident_id}]{tag}")
            harness.restart()
            if not harness.wait_healthy():
                print("  !! services not healthy; recording as infra_error")
                outcomes.append(
                    error_outcome(scenario, architecture, OutcomeStatus.INFRA_ERROR)
                )
                continue
            harness.clear_faults()
            harness.inject(scenario)
            harness.drive(scenario)

            # P1-9: hand the architecture an anonymized id and a symptom-only
            # description — never the scenario's answer-bearing title/id.
            incident = Incident(
                incident_id=incident_id,
                description=scenario.symptom_description(),
                affected_services=[scenario.drive.target],
            )
            try:
                diagnosis = await arch.investigate(incident)
            except Exception as exc:  # a provider failure is not a wrong answer
                print(f"  ! cell failed ({type(exc).__name__}); recording as provider_error")
                outcomes.append(
                    error_outcome(scenario, architecture, OutcomeStatus.PROVIDER_ERROR)
                )
                continue
            finally:
                harness.clear_faults()

            outcome = score_diagnosis(scenario, diagnosis)
            outcomes.append(outcome)
            mark = {"correct": "✓", "incorrect": "✗", "abstained": "∅"}.get(outcome.status, "?")
            print(
                f"  {mark} [{outcome.status}] predicted "
                f"{outcome.predicted_service}/{outcome.predicted_fault} "
                f"| expected {outcome.expected_service}/{outcome.expected_fault} "
                f"| {diagnosis.latency_s * 1000:.0f}ms, {outcome.tool_calls} tool calls, "
                f"${outcome.cost_usd:.6f}"
            )
    return outcomes


def _report(outcomes: list[ScenarioOutcome], label: str) -> None:
    if not outcomes:
        print("\nno outcomes.")
        return
    n = len(outcomes)
    attempted = [o for o in outcomes if o.attempted]
    a = len(attempted)
    correct = sum(o.correct for o in attempted)
    svc = sum(o.service_correct for o in attempted)
    topk = sum(o.service_in_topk for o in attempted)
    avg_latency = sum(o.latency_s for o in attempted) / a if a else 0.0
    total_cost = sum(o.cost_usd for o in attempted)
    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    print(f"\n=== {label}: {n} cells ({a} attempted) ===")
    pct = f"({correct / a:.0%})" if a else "(n/a)"
    print(f"  full root-cause accuracy : {correct}/{a} {pct}")
    print(f"  service accuracy (top-1) : {svc}/{a}")
    print(f"  service in top-k         : {topk}/{a}")
    print(f"  avg diagnose latency     : {avg_latency * 1000:.0f} ms")
    print(f"  total LLM cost           : ${total_cost:.6f}")
    print(f"  outcome breakdown        : {counts}")


_ALL = ["v1", "v2", "v3", "v4", "router"]


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot AI architecture benchmark.")
    parser.add_argument(
        "--architecture", default="v1", help="architecture id, or 'all' for every one"
    )
    parser.add_argument("--repeats", type=int, default=1, help="runs per scenario (variance)")
    args = parser.parse_args()

    from pathlib import Path

    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.report import BenchmarkReport, aggregate, render_markdown
    from opspilot_ai.observability import configure_observability

    configure_observability(get_settings())

    names = _ALL if args.architecture == "all" else [args.architecture]
    report = BenchmarkReport()
    for name in names:
        outcomes = asyncio.run(run(name, args.repeats))
        _report(outcomes, name)
        report.summaries.append(aggregate(name, outcomes, repeats=args.repeats))

    print("\n" + render_markdown(report))
    out = Path("benchmarks") / "report.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(report.model_dump_json(indent=2))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
