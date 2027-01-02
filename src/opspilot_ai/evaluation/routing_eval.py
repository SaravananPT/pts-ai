"""Offline routing evaluation (Phase 15). Deterministic, no LLM calls.

Scores the ROUTING DECISION, not the escalated tier's answer, which would need
live calls. Ground truth for a decision:

* healthy case        → correct route = ``deterministic_healthy`` (0 LLM calls)
* incident, V1+ right → correct route = accept the probe (0 LLM calls)
* incident, V1+ wrong → correct route = escalate (mid or heavy)

Reported per split, for the new evidence router and for the existing router's
acceptance rule (V1 probe, confidence ≥ 0.7 and corroborated), which is the
baseline:

* routing accuracy, with a Wilson CI;
* false healthy shortcuts: an incident answered "healthy" (the critical error);
* missed escalations: a wrong probe answer accepted;
* unnecessary escalations: a correct probe answer escalated (cost only);
* escalation rate and zero-LLM share (the cost proxy);
* accuracy of the zero-LLM portion. The accuracy of escalated cases is NOT
  measured here, because that needs live calls.

The thresholds come from the existing router (0.7) and the gate (a priori). Nothing
is tuned on held-out, which is reported but never used to change the router.

    uv run python -m opspilot_ai.evaluation.routing_eval          # writes JSON
    uv run python -m opspilot_ai.evaluation.routing_eval --check  # CI gate
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry
from opspilot_ai.evaluation.metrics import wilson_interval
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.evaluation.split_catalog import SPLITS, build_split
from opspilot_ai.guardrails.evidence_validation import assess_evidence
from opspilot_ai.remediation.planner import evidence_corroborates
from opspilot_ai.routing.evidence_router import TIER_HEALTHY, TIER_PROBE, decide_route
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.topology import default_topology

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "benchmarks" / "phase15" / "routing_eval.json"
TOPO = default_topology()
# Documented ceiling (Phase 15 measurement), not a tuned target.
MAX_MISSED_ESCALATIONS = {"dev": 2, "heldout": 1}


async def _case(case: DevOpsCase) -> dict[str, Any]:
    tel = FixtureTelemetry(case)
    _, _, evidence, _ = await collect_initial_evidence(tel, TOPO, with_ids=False)
    assessment = assess_evidence(evidence, TOPO.names())
    inc = Incident(incident_id=case.id, description=case.symptom_description())
    probe = await V1PlusLogRules(FixtureTelemetry(case), TOPO).investigate(inc)
    probe_ok = score_diagnosis(case, probe).status.value == "correct"
    new = decide_route(assessment, probe, evidence=evidence)

    # Baseline: the existing AdaptiveRouter's acceptance rule on its V1 probe.
    v1 = await V1Deterministic(FixtureTelemetry(case), TOPO).investigate(inc)
    v1_ok = score_diagnosis(case, v1).status.value == "correct"
    top = v1.top_hypothesis
    old_accept = (
        top is not None
        and top.fault_type != "unknown"
        and top.confidence >= 0.7
        and evidence_corroborates(top, v1.evidence)
    )
    return {
        "id": case.id,
        "family": case.incident_class,
        "healthy": case.expected_healthy,
        "new_tier": new.tier,
        "new_reason": new.reason,
        "probe_correct": probe_ok,
        "old_accept": old_accept,
        "old_probe_correct": v1_ok,
    }


def _score_new(rows: list[dict[str, Any]]) -> dict[str, Any]:
    correct = false_healthy = missed = unnecessary = escalated = zero_llm = zero_ok = 0
    for r in rows:
        tier = r["new_tier"]
        no_llm = tier in (TIER_HEALTHY, TIER_PROBE)
        zero_llm += no_llm
        escalated += not no_llm
        if r["healthy"]:
            ok = tier == TIER_HEALTHY
            zero_ok += ok
        else:
            if tier == TIER_HEALTHY:
                false_healthy += 1
                ok = False
            elif tier == TIER_PROBE:
                ok = r["probe_correct"]
                missed += not ok
                zero_ok += ok
            else:
                ok = not r["probe_correct"]
                unnecessary += r["probe_correct"]
        correct += ok
    return _summary(rows, correct, false_healthy, missed, unnecessary, escalated, zero_llm, zero_ok)


def _score_old(rows: list[dict[str, Any]]) -> dict[str, Any]:
    # The old router has no healthy shortcut: a healthy case on which V1 abstains is
    # escalated (an LLM run on a healthy system, the source of the frozen FPs).
    correct = false_healthy = missed = unnecessary = escalated = zero_llm = zero_ok = 0
    for r in rows:
        accept = r["old_accept"]
        zero_llm += accept
        escalated += not accept
        if r["healthy"]:
            ok = False  # never routed to a no-LLM healthy answer
            if accept:
                missed += 1  # accepted a hypothesis on a healthy system
            else:
                unnecessary += 1
        elif accept:
            ok = r["old_probe_correct"]
            missed += not ok
            zero_ok += ok
        else:
            ok = not r["old_probe_correct"]
            unnecessary += r["old_probe_correct"]
        correct += ok
    return _summary(rows, correct, false_healthy, missed, unnecessary, escalated, zero_llm, zero_ok)


def _summary(
    rows: list[dict[str, Any]],
    correct: int,
    false_healthy: int,
    missed: int,
    unnecessary: int,
    escalated: int,
    zero_llm: int,
    zero_ok: int,
) -> dict[str, Any]:
    n = len(rows)
    lo, hi = wilson_interval(correct, n)
    return {
        "cases": n,
        "routing_accuracy": round(correct / n, 4),
        "routing_accuracy_ci": [round(lo, 4), round(hi, 4)],
        "false_healthy_shortcuts": false_healthy,
        "missed_escalations": missed,
        "unnecessary_escalations": unnecessary,
        "escalation_rate": round(escalated / n, 4),
        "zero_llm_share": round(zero_llm / n, 4),
        "zero_llm_accuracy": round(zero_ok / zero_llm, 4) if zero_llm else None,
    }


async def evaluate() -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "deterministic offline routing evaluation (no LLM calls)",
        "generated_by": "python -m opspilot_ai.evaluation.routing_eval",
        "splits": {},
    }
    for split in SPLITS:
        rows = [await _case(c) for c in build_split(split)]
        tiers: dict[str, int] = {}
        for r in rows:
            tiers[r["new_tier"]] = tiers.get(r["new_tier"], 0) + 1
        out["splits"][split] = {
            "evidence_router": _score_new(rows) | {"tiers": dict(sorted(tiers.items()))},
            "baseline_adaptive_router": _score_old(rows),
            "errors": [
                {k: r[k] for k in ("id", "family", "new_tier", "new_reason", "probe_correct")}
                for r in rows
                if (r["healthy"] and r["new_tier"] != TIER_HEALTHY)
                or (not r["healthy"] and r["new_tier"] == TIER_HEALTHY)
                or (r["new_tier"] == TIER_PROBE and not r["probe_correct"])
            ],
        }
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    result = json.loads(json.dumps(asyncio.run(evaluate())))
    if a.check:
        if json.loads(RESULTS.read_text()) != result:
            print("FAIL: routing evaluation differs from committed results")
            return 1
        for split, r in result["splits"].items():
            e = r["evidence_router"]
            # Absolute rule: an incident must never get the no-LLM healthy answer.
            if e["false_healthy_shortcuts"]:
                print(f"FAIL: {split}: incident routed to the healthy shortcut")
                return 1
            # Regression rule: missed escalations may not exceed the documented
            # count (all are unseen mechanisms V1+ mislabels; see EVALUATION_P15).
            if e["missed_escalations"] > MAX_MISSED_ESCALATIONS[split]:
                print(f"FAIL: {split}: missed escalations regressed")
                return 1
        print("OK: routing evaluation reproduces committed results")
        return 0
    RESULTS.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(
        json.dumps(
            {s: {k: v for k, v in r.items() if k != "errors"} for s, r in result["splits"].items()},
            indent=1,
        )
    )
    print(
        "errors:",
        json.dumps({s: r["errors"] for s, r in result["splits"].items()}, indent=1)[:3000],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
