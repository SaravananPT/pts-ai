"""Generate the public "Try an incident" demo from recorded held-out results.

The public dashboard has no backend, so it replays what the evidence router really
answered during the held-out run. Nothing here is written by hand except the
short titles. The cases are hand-picked to show different paths, including a miss.

    python -m opspilot_ai.evaluation.demo_data
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_RUN = Path("benchmarks/live/heldout_run1")
_DATASET = Path("evaluation_data/phase15/heldout.jsonl")
_OUTPUT = Path("frontend/src/demo.generated.ts")

# case id -> (title, why it is interesting)
CASES: dict[str, tuple[str, str]] = {
    "p15-heldout-022": ("Checkout is failing", "A common failure, solved by free rules."),
    "p15-heldout-017": (
        "A log line tries to trick the AI",
        "The system is healthy, but a log contains a planted instruction.",
    ),
    "p15-heldout-049": ("Two things broke at once", "Needs the full agent team."),
    "p15-heldout-021": ("Orders are slow", "Rules are unsure, so it asks an LLM once."),
    "p15-heldout-029": ("A failure type it never saw", "A mechanism kept out of development."),
    "p15-heldout-033": ("One it got wrong", "An honest miss: right service, wrong fault."),
}


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _answer(outcome: dict[str, Any]) -> str:
    # "none" is a hypothesis without a named service; it still asserts a fault.
    service, fault = outcome["predicted_service"], outcome["predicted_fault"]
    if not fault:
        return "healthy"
    return f"{service} / {fault}" if service != "none" else f"unnamed service / {fault}"


def build(root: Path = Path()) -> list[dict[str, Any]]:
    """Join dataset, outcome and raw diagnosis for each selected case."""
    dataset = {c["id"]: c for c in _jsonl(root / _DATASET)}
    outcomes = {
        (o["architecture"], o["scenario_id"]): o for o in _jsonl(root / _RUN / "outcomes.jsonl")
    }
    demo: list[dict[str, Any]] = []
    for case_id, (title, why) in CASES.items():
        case, ours = dataset[case_id], outcomes[("evidence_router", case_id)]
        raw = json.loads((root / _RUN / "raw" / "evidence_router" / f"{case_id}.json").read_text())
        top = raw["hypotheses"][0] if raw["hypotheses"] else None
        route = next(
            (e["observation"] for e in raw["evidence"] if e["source"] == "router"), "not recorded"
        )
        expected = case["expected_root_cause"]
        also = [
            f"{c['service']} / {c['fault_type']}" for c in case["expected_root_causes_secondary"]
        ]
        demo.append(
            {
                "id": case_id,
                "title": title,
                "why": why,
                "symptom": case["symptom"],
                "services": [
                    {
                        "name": name,
                        "reachable": s["reachable"],
                        "errorPct": round(100 * s["error_requests"] / s["total_requests"])
                        if s["total_requests"]
                        else None,
                        "latencyMs": round(s["avg_latency_s"] * 1000),
                        "logs": s["logs"],
                    }
                    for name, s in case["signals"].items()
                ],
                "solver": raw["architecture"].split("->")[-1],
                "route": route,
                "answer": _answer(ours),
                "confidence": top["confidence"] if top else None,
                "rationale": top["rationale"] if top else raw["abstention_reason"] or "",
                "cited": top["supporting_evidence"] if top else [],
                "nextStep": raw["recommended_remediation"],
                "expected": "healthy"
                if case["expected_healthy"]
                else f"{expected['service']} / {expected['fault_type']}",
                "expectedAlso": also,
                "correct": ours["status"] == "correct",
                "llmCalls": ours["llm_calls"],
                "latencyS": round(ours["latency_s"], 1),
                "costUsd": round(ours["cost_usd"], 5),
                "v4Answer": _answer(outcomes[("v4_langgraph", case_id)]),
                "v4Correct": outcomes[("v4_langgraph", case_id)]["status"] == "correct",
            }
        )
    return demo


def render(root: Path = Path()) -> str:
    """Render the typed TypeScript module."""
    cases = json.dumps(build(root), indent=2, ensure_ascii=False)
    return (
        "// AUTO-GENERATED from benchmarks/live/heldout_run1 by\n"
        "// `python -m opspilot_ai.evaluation.demo_data`. Do not edit by hand.\n"
        "import type { DemoCase } from './Demo';\n\n"
        f"export const demoCases: DemoCase[] = {cases};\n"
    )


if __name__ == "__main__":
    _OUTPUT.write_text(render())
    print(f"wrote {_OUTPUT}")
