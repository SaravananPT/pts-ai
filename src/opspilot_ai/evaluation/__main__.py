"""Run the benchmark: ``python -m opspilot_ai.evaluation [--architecture v1]``.

For each scenario: restart the stack (fresh metrics), inject the fault, drive
traffic, run the architecture, and score the diagnosis against ground truth.
V1 makes no LLM calls, so this run is free.
"""

from __future__ import annotations

import argparse
import asyncio

from opspilot_ai.architectures.base import Architecture
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v2_single_agent import V2SingleAgent
from opspilot_ai.config.settings import get_settings
from opspilot_ai.evaluation.harness import SimHarness
from opspilot_ai.evaluation.runner import ScenarioOutcome, score_diagnosis
from opspilot_ai.evaluation.scenarios import load_scenarios
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.telemetry import TelemetryTool
from opspilot_ai.tools.topology import default_topology


def build_architecture(name: str) -> Architecture:
    topology = default_topology()
    telemetry = TelemetryTool(topology.endpoints())
    if name == "v1":
        return V1Deterministic(telemetry, topology)
    if name == "v2":
        return V2SingleAgent(_chat_model(), telemetry, topology)
    if name == "v3":
        from opspilot_ai.architectures.v3_sequential import V3Sequential

        return V3Sequential(_chat_model(), telemetry, topology)
    if name == "v4":
        from opspilot_ai.architectures.v4_langgraph import V4LangGraph

        return V4LangGraph(_chat_model(), telemetry, topology)
    if name in ("router", "router4"):
        from opspilot_ai.routing.router import AdaptiveRouter

        v1 = V1Deterministic(telemetry, topology)
        if name == "router4":
            from opspilot_ai.architectures.v4_langgraph import V4LangGraph

            return AdaptiveRouter(v1, V4LangGraph(_chat_model(), telemetry, topology))
        return AdaptiveRouter(v1, V2SingleAgent(_chat_model(), telemetry, topology))
    raise ValueError(f"unknown/unsupported architecture: {name}")


def _chat_model() -> object:
    # Imported lazily so V1-only runs need no LangChain / LLM config.
    from opspilot_ai.architectures.langchain_model import build_chat_model

    return build_chat_model(get_settings().llm)


async def run(architecture: str) -> list[ScenarioOutcome]:
    arch = build_architecture(architecture)
    harness = SimHarness()
    scenarios = load_scenarios()
    outcomes: list[ScenarioOutcome] = []

    for scenario in scenarios:
        print(f"\n▶ {scenario.id} ({scenario.difficulty})")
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
        diagnosis = await arch.investigate(incident)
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


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot AI architecture benchmark.")
    parser.add_argument(
        "--architecture", default="v1", help="architecture id: v1 | v2 | v3 | router"
    )
    args = parser.parse_args()
    outcomes = asyncio.run(run(args.architecture))
    _report(outcomes, args.architecture)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
