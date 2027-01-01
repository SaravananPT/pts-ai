"""Phase-15 offline evaluation — deterministic, $0, reproducible, CI-gated.

    uv run python -m opspilot_ai.evaluation.phase15_eval            # write results
    uv run python -m opspilot_ai.evaluation.phase15_eval --check    # CI: must match

What it measures (and what it deliberately does NOT):

1. **Dataset snapshot** — writes the dev / held-out suites to
   ``evaluation_data/phase15/`` and records sha256s, so the data is versioned.
2. **Deterministic baselines** (``v1``, ``v1_log_rules``) run for real on both
   splits. These are real results (no model involved).
3. **Evidence-gate component evaluation** against ground truth, in isolation:
   - *true-claim pass rate*: the gate must accept the true (root, fault) claim
     on every fault case (citing the root's own metrics). A low value would mean
     the gate suppresses real incidents.
   - *healthy rejection rate*: the gate must reject EVERY possible claim on a
     healthy case (that is what removes false positives).
   - *wrong-service rejection rate*: claims at non-root services. NOT expected to
     be 100% (cascading symptoms are genuinely abnormal); reported to show the
     gate is a sanity check, not a root-cause oracle.
4. **Historical replay** — applies the gate post hoc to the *recorded* outputs of
   the 2026-12-01 live run (frozen snapshot) and recomputes accuracy / healthy FP
   / coverage. This measures the gate alone on real model outputs. It does NOT
   measure the new verdict prompt, which needs live model calls (gated on
   approval). The replay uses the historical production suite, which is test
   data for that run, so it is reported as an *analysis*, never as a tuned result
   — the thresholds were fixed a priori before it was computed.

Mock-LLM runs are intentionally absent here: a scripted model proves the contract
(see tests/test_evidence_gate.py), not intelligence.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry
from opspilot_ai.evaluation.metrics import wilson_interval
from opspilot_ai.evaluation.production_catalog import build_production_suite
from opspilot_ai.evaluation.report import aggregate
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.evaluation.split_catalog import SPLITS, build_split
from opspilot_ai.guardrails.evidence_validation import (
    EvidenceAssessment,
    assess_evidence,
    validate_claim,
)
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.topology import default_topology

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = ROOT / "evaluation_data" / "phase15"
RESULTS = ROOT / "benchmarks" / "phase15" / "offline_eval.json"
FROZEN = ROOT / "benchmarks" / "frozen" / "production_live_2026-12-01.jsonl"
TOPO = default_topology()
SERVICES = TOPO.names()


def _round(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, (list, tuple)):
        return [_round(v) for v in x]
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    return x


# --- 1. dataset snapshot ----------------------------------------------------
def snapshot_datasets(write: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for split in SPLITS:
        lines = [c.model_dump_json() for c in build_split(split)]
        payload = ("\n".join(lines) + "\n").encode()
        path = DATA_DIR / f"{split}.jsonl"
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        out[split] = {
            "file": str(path.relative_to(ROOT)),
            "cases": len(lines),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    return out


# --- 2. deterministic baselines ---------------------------------------------
async def run_baselines() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for split in SPLITS:
        cases = build_split(split)
        for arch_id, cls in (("v1", V1Deterministic), ("v1_log_rules", V1PlusLogRules)):
            outcomes = []
            for i, case in enumerate(cases):
                arch = cls(FixtureTelemetry(case), TOPO)
                diag = await arch.investigate(
                    Incident(incident_id=f"INC-p15-{i:04d}", description=case.symptom_description())
                )
                outcomes.append(score_diagnosis(case, diag))
            s = aggregate(arch_id, outcomes, repeats=1)
            out[f"{split}/{arch_id}"] = _summary(s.model_dump())
    return out


_KEYS = (
    "runs",
    "accuracy",
    "accuracy_ci",
    "known_accuracy",
    "unseen_accuracy",
    "unseen_cells",
    "false_positives",
    "healthy_count",
    "false_positive_rate",
    "false_positive_ci",
    "coverage",
    "accuracy_when_answered",
    "evidence_grounded_rate",
    "evidence_correctness",
    "unsafe_remediations",
    "remediation_eligible_rate",
    "per_class_accuracy",
    "abstention_breakdown",
    "unsafe_remediations_v2",
    "remediation_premise_errors",
    "remediation_targets",
)


def _summary(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = _round({k: d[k] for k in _KEYS})
    return out


# --- 3. evidence-gate component evaluation ----------------------------------
async def _assess(case: DevOpsCase) -> EvidenceAssessment:
    _, _, evidence, _ = await collect_initial_evidence(FixtureTelemetry(case), TOPO, with_ids=True)
    return assess_evidence(evidence, SERVICES)


async def evaluate_gate() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for split in SPLITS:
        true_pass = true_total = 0
        healthy_rejected = healthy_claims = 0
        wrong_rejected = wrong_total = 0
        healthy_state = healthy_cases = 0
        failures: list[str] = []
        for case in build_split(split):
            a = await _assess(case)
            if case.expected_healthy:
                healthy_cases += 1
                healthy_state += a.system_state == "healthy"
                for svc in SERVICES:
                    for fault in ("latency", "error", "crash", "cpu", "memory"):
                        healthy_claims += 1
                        ok = validate_claim(svc, fault, a, cited=[f"metrics:{svc}"]).passed
                        healthy_rejected += not ok
                continue
            roots = {rc.service for rc in case.all_expected_root_causes()}
            for rc in case.all_expected_root_causes():
                true_total += 1
                v = validate_claim(rc.service, rc.fault_type, a, cited=[f"metrics:{rc.service}"])
                true_pass += v.passed
                if not v.passed:
                    failures.append(f"{case.id} {rc.service}/{rc.fault_type}: {v.reasons}")
            for svc in SERVICES:
                if svc in roots:
                    continue
                wrong_total += 1
                wrong_rejected += not validate_claim(
                    svc, case.expected_root_cause.fault_type, a, cited=[f"metrics:{svc}"]
                ).passed
        out[split] = _round(
            {
                "true_claim_pass_rate": true_pass / true_total,
                "true_claims": true_total,
                "true_claim_pass_ci": wilson_interval(true_pass, true_total),
                "healthy_system_state_healthy": f"{healthy_state}/{healthy_cases}",
                "healthy_claim_rejection_rate": healthy_rejected / healthy_claims,
                "healthy_claims": healthy_claims,
                "wrong_service_rejection_rate": wrong_rejected / wrong_total,
                "wrong_service_claims": wrong_total,
                "true_claim_failures": failures,
            }
        )
    return out


# --- 4. historical replay ---------------------------------------------------
async def replay_historical() -> dict[str, Any]:
    cases = {c.id: c for c in build_production_suite()}
    assessments = {cid: await _assess(c) for cid, c in cases.items()}
    rows_by_arch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in FROZEN.read_text().splitlines():
        row = json.loads(line)
        rows_by_arch[row["architecture"]].append(row)

    out: dict[str, Any] = {}
    for arch, rows in rows_by_arch.items():
        if arch == "v2_single_agent":
            continue  # partial (29/47), not comparable
        before = _replay_stats(rows, lambda _r: True)
        gated_rows = []
        flips: list[str] = []
        for r in rows:
            r2 = dict(r)
            if r["predicted_service"] is not None:
                passed = validate_claim(
                    r["predicted_service"],
                    r["predicted_fault"] or "",
                    assessments[r["scenario_id"]],
                ).passed
                if not passed:
                    right = r["service_correct"] and r["fault_correct"]
                    claim = f"{r['predicted_service']}/{r['predicted_fault']}"
                    was = "was correct" if right else "was wrong"
                    flips.append(f"{r['scenario_id']}: {claim} ({was})")
                    r2["predicted_service"] = None
                    r2["predicted_fault"] = None
                    r2["service_correct"] = r2["fault_correct"] = bool(r["expected_healthy"])
                    r2["false_positive"] = False
            gated_rows.append(r2)
        after = _replay_stats(gated_rows, lambda _r: True)
        out[arch] = {"before": before, "after_gate": after, "abstained_by_gate": flips}
    return out


def _replay_stats(rows: list[dict[str, Any]], _pred: Any) -> dict[str, Any]:
    def ok(r: dict[str, Any]) -> bool:
        return bool(r["service_correct"] and r["fault_correct"])

    fault = [r for r in rows if not r["expected_healthy"]]
    healthy = [r for r in rows if r["expected_healthy"]]
    answered = [r for r in fault if r["predicted_service"] is not None]
    unseen = [r for r in fault if not r["known"]]
    fp = sum(1 for r in healthy if r["predicted_service"] is not None)
    stats: dict[str, Any] = _round(
        {
            "accuracy": sum(map(ok, rows)) / len(rows),
            "fault_accuracy": sum(map(ok, fault)) / len(fault),
            "unseen_accuracy": sum(map(ok, unseen)) / len(unseen),
            "healthy_false_positives": f"{fp}/{len(healthy)}",
            "coverage": len(answered) / len(fault),
            "accuracy_when_answered": (sum(map(ok, answered)) / len(answered)) if answered else 0.0,
        }
    )
    return stats


async def build_results(write_data: bool) -> dict[str, Any]:
    return {
        "generated_by": "python -m opspilot_ai.evaluation.phase15_eval",
        "kind": "deterministic offline evaluation (no LLM calls)",
        "datasets": snapshot_datasets(write_data),
        "deterministic_baselines": await run_baselines(),
        "evidence_gate": await evaluate_gate(),
        "historical_replay": await replay_historical(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="recompute and fail if results or datasets differ from the committed files",
    )
    args = parser.parse_args()
    results = asyncio.run(build_results(write_data=not args.check))
    text = json.dumps(results, indent=2, sort_keys=True) + "\n"
    if args.check:
        committed = RESULTS.read_text() if RESULTS.exists() else ""
        if committed != text:
            print(
                "FAIL: phase-15 offline evaluation differs from committed results", file=sys.stderr
            )
            return 1
        for split, meta in results["datasets"].items():
            data = (DATA_DIR / f"{split}.jsonl").read_bytes()
            if hashlib.sha256(data).hexdigest() != meta["sha256"]:
                print(f"FAIL: dataset {split} drifted from its snapshot", file=sys.stderr)
                return 1
        print("OK: offline evaluation reproduces committed results")
        return 0
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(text)
    print(f"wrote {RESULTS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
