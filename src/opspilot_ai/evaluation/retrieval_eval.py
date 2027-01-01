"""Runbook and memory retrieval evaluation (Phase 15). Deterministic, no LLM.

Runbook selection: for every dev+held-out incident case, the query is the
diagnosis an architecture actually produced (V1+), as it is in the pipeline. The
relevant runbook is the one whose ``fault_types`` contains the case's TRUE fault.
Reported: P@1 (equal to accuracy@1 here: one relevant runbook per case), MRR over
the full ranking, and the same with the TRUE fault as query (retriever-only
ceiling). Comparing the two separates retriever errors from diagnosis errors.

Why no semantic or hybrid retrieval: the library has 5 runbooks keyed by fault
type. With the true fault as query, keyword retrieval reaches the ceiling
(below), so embeddings could only add cost and a model dependency. Revisit when
the corpus is larger and free-text.

    uv run python -m opspilot_ai.evaluation.retrieval_eval
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
from opspilot_ai.evaluation.split_catalog import SPLITS, build_split
from opspilot_ai.knowledge.runbooks import default_runbooks
from opspilot_ai.schemas.incident import Incident
from opspilot_ai.tools.topology import default_topology

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "benchmarks" / "phase15" / "retrieval_eval.json"
TOPO = default_topology()


def _rank(fault: str, query: str) -> list[str]:
    lib = default_runbooks()
    terms = re.findall(r"[a-zA-Z0-9_-]+", query.lower())
    ranked = sorted(lib.all(), key=lambda r: r.score(fault, terms), reverse=True)
    return [r.id for r in ranked if r.score(fault, terms) > 0]


def _metrics(ranks: list[list[str]], relevant: list[set[str]]) -> dict[str, Any]:
    p1 = sum(1 for r, rel in zip(ranks, relevant, strict=True) if r and r[0] in rel)
    rr = []
    for r, rel in zip(ranks, relevant, strict=True):
        pos = next((i for i, x in enumerate(r) if x in rel), None)
        rr.append(1 / (pos + 1) if pos is not None else 0.0)
    n = len(ranks)
    return {"cases": n, "p_at_1": round(p1 / n, 4), "mrr": round(sum(rr) / n, 4)}


async def evaluate() -> dict[str, Any]:
    lib = default_runbooks()
    out: dict[str, Any] = {"kind": "deterministic runbook retrieval evaluation", "splits": {}}
    for split in SPLITS:
        pipeline_ranks, oracle_ranks, relevant = [], [], []
        for case in build_split(split):
            if case.expected_healthy:
                continue  # no runbook is relevant to a healthy system
            true_fault = case.expected_root_cause.fault_type
            rel = {r.id for r in lib.all() if true_fault in r.fault_types}
            inc = Incident(incident_id=case.id, description=case.symptom_description())
            d = await V1PlusLogRules(FixtureTelemetry(case), TOPO).investigate(inc)
            top = d.top_hypothesis
            q = f"{top.service} {top.rationale}" if top else case.symptom_description()
            pipeline_ranks.append(_rank(top.fault_type if top else "", q))
            oracle_ranks.append(_rank(true_fault, case.symptom_description()))
            relevant.append(rel)
        out["splits"][split] = {
            "pipeline_query_v1plus_diagnosis": _metrics(pipeline_ranks, relevant),
            "oracle_query_true_fault": _metrics(oracle_ranks, relevant),
        }
    return out


def main() -> int:
    """``--check`` (CI): recompute and require an exact match with the committed
    results, plus a perfect retriever ceiling (oracle P@1 = 1.0)."""
    import sys

    r = asyncio.run(evaluate())
    if "--check" in sys.argv:
        committed = json.loads(RESULTS.read_text())
        ceiling = all(v["oracle_query_true_fault"]["p_at_1"] == 1.0 for v in r["splits"].values())
        ok = r == committed and ceiling
        print("OK: retrieval_eval reproduces" if ok else "FAIL: retrieval_eval drifted")
        return 0 if ok else 1
    RESULTS.write_text(json.dumps(r, indent=2, sort_keys=True) + "\n")
    print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
