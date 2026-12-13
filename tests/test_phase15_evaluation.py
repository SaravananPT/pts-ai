"""Phase 15 evaluation infrastructure: datasets, metrics, scoring, regression gate.

Deterministic assertions only (no LLM): these protect the *measurement*, so a
future change cannot quietly move the goalposts.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

from opspilot_ai.evaluation.failure_model import held_out_mechanisms, known_mechanisms
from opspilot_ai.evaluation.metrics import brier_score, expected_calibration_error, wilson_interval
from opspilot_ai.evaluation.runner import score_diagnosis
from opspilot_ai.evaluation.split_catalog import (
    DEV,
    HELDOUT,
    build_split,
    heldout_only_mechanisms,
)
from opspilot_ai.schemas.incident import (
    Diagnosis,
    DiagnosisStatus,
    Evidence,
    Hypothesis,
    Verdict,
)

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "phase15" / "offline_eval.json"


# --- metrics: hand-computed reference values --------------------------------
def test_wilson_interval_reference_values() -> None:
    lo, hi = wilson_interval(4, 4)  # the historical "100% FP" on 4 healthy cases
    assert math.isclose(lo, 0.5101, abs_tol=1e-4) and hi == 1.0
    lo, hi = wilson_interval(0, 17)
    assert lo == 0.0 and math.isclose(hi, 0.1843, abs_tol=1e-4)
    assert wilson_interval(0, 0) == (0.0, 0.0)


def test_ece_and_brier_reference_values() -> None:
    conf, ok = [0.9, 0.9, 0.6, 0.2], [True, False, True, False]
    # bins: 0.9 -> acc 0.5 conf 0.9 (w .5); 0.6 -> acc 1 conf .6 (w .25); 0.2 -> 0 vs .2 (w .25)
    assert math.isclose(expected_calibration_error(conf, ok), 0.5 * 0.4 + 0.25 * 0.4 + 0.25 * 0.2)
    assert math.isclose(brier_score(conf, ok), (0.01 + 0.81 + 0.16 + 0.04) / 4)
    assert expected_calibration_error([], []) == 0.0
    with pytest.raises(ValueError):
        brier_score([0.1], [])


# --- datasets: versioned, disjoint, leak-free ---------------------------------
def test_splits_reproduce_committed_snapshots() -> None:
    meta = json.loads(RESULTS.read_text())["datasets"]
    for split in (DEV, HELDOUT):
        payload = ("\n".join(c.model_dump_json() for c in build_split(split)) + "\n").encode()
        assert hashlib.sha256(payload).hexdigest() == meta[split]["sha256"]
        committed = (ROOT / meta[split]["file"]).read_bytes()
        assert committed == payload, f"{split} snapshot drifted"


def test_heldout_unseen_mechanisms_never_appear_in_dev_or_history() -> None:
    heldout_only = {m.mechanism for m in heldout_only_mechanisms()}
    dev_mechs = {c.mechanism for c in build_split(DEV)}
    historic = {m.mechanism for m in (*known_mechanisms(), *held_out_mechanisms())}
    assert heldout_only.isdisjoint(historic)
    assert not any(any(h in m for h in heldout_only) for m in dev_mechs)
    heldout_unseen = {c.mechanism for c in build_split(HELDOUT) if c.incident_class == "unseen"}
    assert heldout_unseen <= heldout_only


def test_splits_are_disjoint_and_balanced() -> None:
    dev, held = build_split(DEV), build_split(HELDOUT)
    assert {c.id for c in dev}.isdisjoint({c.id for c in held})
    dev_sigs = {json.dumps({k: v.model_dump() for k, v in c.signals.items()}) for c in dev}
    held_sigs = {json.dumps({k: v.model_dump() for k, v in c.signals.items()}) for c in held}
    assert dev_sigs.isdisjoint(held_sigs)
    for cases in (dev, held):
        assert sum(c.expected_healthy for c in cases) == 17
        assert sum(not c.known for c in cases) == 8


def test_no_ground_truth_leaks_into_what_architectures_see() -> None:
    for split in (DEV, HELDOUT):
        for c in build_split(split):
            visible = json.dumps({k: v.model_dump() for k, v in c.signals.items()}) + c.symptom
            for mech in c.mechanism.split("+"):
                if mech:
                    assert mech not in visible, f"{c.id} leaks mechanism id {mech}"
            for field in ("expected_root_cause", "expected_healthy", "incident_class", "known"):
                assert f'"{field}"' not in visible
            assert c.symptom.startswith(("Customer-facing", "Monitoring flagged"))


# --- scoring ----------------------------------------------------------------
def _case() -> object:
    return next(c for c in build_split(DEV) if c.incident_class == "known")


def test_ground_truth_grounding_is_independent_of_signature_table() -> None:
    case = _case()
    root = case.expected_root_cause.service  # type: ignore[attr-defined]
    ev = [Evidence(source=f"metrics:{root}", service=root, observation="x")]
    good = Diagnosis(
        incident_id="i",
        architecture="a",
        hypotheses=[
            Hypothesis(
                service=root,
                fault_type="cpu",  # wrong fault: grounding is about the cited place
                confidence=0.5,
                rationale="",
                supporting_evidence=[f"metrics:{root}"],
            )
        ],
        evidence=ev,
    )
    o = score_diagnosis(case, good)  # type: ignore[arg-type]
    assert o.evidence_grounded and o.citation_valid is True
    fabricated = good.model_copy(deep=True)
    fabricated.hypotheses[0].supporting_evidence = ["metrics:ghost-service"]
    assert score_diagnosis(case, fabricated).citation_valid is False  # type: ignore[arg-type]


def test_abstention_kinds_are_distinguished() -> None:
    healthy = next(c for c in build_split(DEV) if c.expected_healthy)
    base = Diagnosis(incident_id="i", architecture="a", status=DiagnosisStatus.INCONCLUSIVE)
    kinds = {
        "explicit_healthy": base.model_copy(update={"verdict": Verdict.HEALTHY}),
        "evidence_gate": base.model_copy(
            update={
                "verdict": Verdict.INSUFFICIENT_EVIDENCE,
                "abstention_reason": "claim x rejected by evidence gate: ...",
            }
        ),
        "explicit_insufficient": base.model_copy(
            update={"verdict": Verdict.INSUFFICIENT_EVIDENCE, "abstention_reason": "model"}
        ),
        "no_output": base.model_copy(update={"abstention_reason": "no valid model output"}),
        "no_hypothesis": base,
    }
    for kind, diag in kinds.items():
        o = score_diagnosis(healthy, diag)
        assert o.abstention_kind == kind
        assert not o.false_positive  # safety: no hypothesis => no FP either way


# --- regression gate --------------------------------------------------------
def test_offline_evaluation_matches_committed_results() -> None:
    import asyncio

    from opspilot_ai.evaluation.phase15_eval import build_results

    fresh = asyncio.run(build_results(write_data=False))
    committed = json.loads(RESULTS.read_text())
    assert json.loads(json.dumps(fresh, sort_keys=True)) == committed


def test_regression_acceptance_criteria() -> None:
    r = json.loads(RESULTS.read_text())
    for split in (DEV, HELDOUT):
        gate = r["evidence_gate"][split]
        assert gate["true_claim_pass_rate"] == 1.0  # never suppress a real root cause
        assert gate["healthy_claim_rejection_rate"] == 1.0  # never accept a healthy-system claim
    for arch, res in r["historical_replay"].items():
        before, after = res["before"], res["after_gate"]
        # The gate may only remove answers; it must never lose a correct one.
        assert after["fault_accuracy"] == before["fault_accuracy"], arch
        assert after["unseen_accuracy"] == before["unseen_accuracy"], arch
        assert after["healthy_false_positives"].startswith("0/"), arch
        assert all("was wrong" in f for f in res["abstained_by_gate"]), arch
