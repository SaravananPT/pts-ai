"""Run the benchmark: ``python -m opspilot_ai.evaluation [--architecture v1]``.

For each scenario: restart the stack (fresh metrics), inject the fault, drive
traffic, run the architecture, and score the diagnosis against ground truth.
V1 makes no LLM calls, so this run is free.
"""

from __future__ import annotations

import argparse
import asyncio

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.evaluation.harness import SimHarness
from opspilot_ai.evaluation.runner import ScenarioOutcome, score_diagnosis
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.schemas.incident import Diagnosis, Incident


async def run(architecture: str, repeats: int = 1) -> list[ScenarioOutcome]:
    arch = build_architecture(architecture)
    harness = SimHarness()
    scenarios = load_scenarios()
    outcomes: list[ScenarioOutcome] = []

    for rep in range(repeats):
        for scenario in scenarios:
            tag = f" (run {rep + 1}/{repeats})" if repeats > 1 else ""
            print(f"\n▶ {scenario.id} ({scenario.difficulty}){tag}")
            harness.restart()
            if not harness.wait_healthy():
                print("  !! services not healthy; skipping")
                continue
            harness.clear_faults()
            harness.inject(scenario)
            harness.drive(scenario)

            incident = Incident(
                incident_id=scenario.id,
                description=scenario.title,
                affected_services=[scenario.drive.target],
            )
            try:
                diagnosis = await arch.investigate(incident)
            except Exception as exc:  # one bad cell must not kill the whole run
                print(f"  ! cell failed ({type(exc).__name__}); recording as miss")
                diagnosis = Diagnosis(incident_id=scenario.id, architecture=architecture)
            finally:
                harness.clear_faults()

            outcome = score_diagnosis(scenario, diagnosis)
            outcomes.append(outcome)
            mark = "✓" if outcome.correct else "✗"
            print(
                f"  {mark} predicted {outcome.predicted_service}/{outcome.predicted_fault} "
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
    correct = sum(o.correct for o in outcomes)
    svc = sum(o.service_correct for o in outcomes)
    topk = sum(o.service_in_topk for o in outcomes)
    avg_latency = sum(o.latency_s for o in outcomes) / n
    total_cost = sum(o.cost_usd for o in outcomes)
    print(f"\n=== {label}: {n} scenarios ===")
    print(f"  full root-cause accuracy : {correct}/{n} ({correct / n:.0%})")
    print(f"  service accuracy (top-1) : {svc}/{n} ({svc / n:.0%})")
    print(f"  service in top-k         : {topk}/{n} ({topk / n:.0%})")
    print(f"  avg diagnose latency     : {avg_latency * 1000:.0f} ms")
    print(f"  total LLM cost           : ${total_cost:.6f}")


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
