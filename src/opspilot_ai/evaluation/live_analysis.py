"""Paired comparisons and repeated-run consistency over the live campaign.

* **Paired comparison** (same split, same run, cases both architectures
  completed): exact two-sided McNemar test on the discordant pairs. b = A
  correct and B not; c = B correct and A not; p = min(1, 2 * P[X <= min(b, c)])
  with X ~ Binomial(b + c, 0.5). A non-significant p is **not** evidence of
  equivalence: it is reported as "no significant difference detected", with
  the discordant counts, so the reader can see how little the data says.
* **Repeated-run consistency** (same split, cases completed in every run):
  per-case agreement (identical status in all runs), accuracy per run, mean,
  min, max and population SD.
* **Deterministic baselines** (V1, V1+) are run offline here at $0 on the same
  cases: identical across runs by construction.

    uv run python -m opspilot_ai.evaluation.live_analysis   # writes benchmarks/live/analysis.json
"""

from __future__ import annotations

import asyncio
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from opspilot_ai.evaluation.live_batch import CAMPAIGN, LIVE, ROOT, Ledger, all_runs
from opspilot_ai.evaluation.live_store import LiveResultStore

OUT = LIVE / "analysis.json"

# Controlled comparisons requested for the final report (stored names).
PAIRS: tuple[tuple[str, str, str], ...] = (
    ("deterministic vs single LLM", "v1_log_rules", "llm_single"),
    ("single LLM vs single agent", "llm_single", "v2_single_agent"),
    ("single agent vs multi-agent (parallel)", "v2_single_agent", "v4_langgraph"),
    ("sequential vs parallel", "v3_sequential", "v4_langgraph"),
    ("V4 vs V5 (local vs A2A, original)", "v4_langgraph", "v5_a2a"),
    ("V4e vs V5e (local vs A2A, evidence-gated)", "v4e_evidence_gated", "v5e_evidence_gated"),
    ("router_e vs router_e5", "evidence_router", "evidence_router_a2a"),
    ("fixed v4e vs adaptive router_e", "v4e_evidence_gated", "evidence_router"),
    ("fixed v5e vs adaptive router_e5", "v5e_evidence_gated", "evidence_router_a2a"),
    ("original V4 vs evidence-gated V4e", "v4_langgraph", "v4e_evidence_gated"),
    ("original V5 vs evidence-gated V5e", "v5_a2a", "v5e_evidence_gated"),
    ("historical router vs router_e", "adaptive_router", "evidence_router"),
    ("deterministic V1+ vs router_e", "v1_log_rules", "evidence_router"),
)


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return float(min(1.0, 2 * tail))


def _status(rows: list[Any]) -> dict[str, str]:
    return {o.scenario_id: o.status.value for o in rows}


def paired(a: dict[str, str], b: dict[str, str]) -> dict[str, Any]:
    common = sorted(set(a) & set(b))
    ac = sum(a[c] == "correct" for c in common)
    bc = sum(b[c] == "correct" for c in common)
    b_only_a = sum(a[c] == "correct" and b[c] != "correct" for c in common)
    c_only_b = sum(b[c] == "correct" and a[c] != "correct" for c in common)
    p = mcnemar_exact(b_only_a, c_only_b)
    return {
        "paired_cases": len(common),
        "a_correct": ac,
        "b_correct": bc,
        "a_only_correct": b_only_a,
        "b_only_correct": c_only_b,
        "mcnemar_exact_p": round(p, 4),
        "conclusion": (
            "insufficient paired cases"
            if len(common) < 10
            else (
                f"significant at 0.05 ({'A' if b_only_a > c_only_b else 'B'} better)"
                if p < 0.05
                else "no significant difference detected (NOT evidence of equivalence)"
            )
        ),
    }


def _deterministic(split: str) -> dict[str, dict[str, str]]:
    from opspilot_ai.architectures.v1_deterministic import V1Deterministic
    from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
    from opspilot_ai.evaluation.runner import score_diagnosis
    from opspilot_ai.evaluation.split_catalog import build_split
    from opspilot_ai.schemas.incident import Incident
    from opspilot_ai.tools.topology import default_topology

    topo = default_topology()
    out: dict[str, dict[str, str]] = {"v1_deterministic": {}, "v1_log_rules": {}}

    async def run() -> None:
        for case in build_split(split):
            tel = FixtureTelemetry(case)
            for arch in (V1Deterministic(tel, topo), V1PlusLogRules(tel, topo)):
                d = await arch.investigate(
                    Incident(incident_id=f"INC-{case.id}", description=case.symptom_description())
                )
                out[arch.name][case.id] = score_diagnosis(case, d).status.value

    asyncio.run(run())
    return out


def analyse() -> dict[str, Any]:
    runs = all_runs()
    by_split: dict[str, dict[int, dict[str, dict[str, str]]]] = defaultdict(dict)
    for split, run, d in runs:
        store = LiveResultStore(d / "outcomes.jsonl")
        by_split[split][run] = {a: _status(store.for_arch(a)) for a in store.architectures()}
    result: dict[str, Any] = {
        "kind": "LIVE campaign analysis (paired exact McNemar; repeated-run consistency)",
        "runs": [f"{s}_run{r}" for s, r, _ in runs],
        "splits": {},
    }
    for split, per_run in sorted(by_split.items()):
        det = _deterministic(split)
        s_out: dict[str, Any] = {"paired": {}, "consistency": {}}
        for run, archs in sorted(per_run.items()):
            table = {**det, **archs}
            s_out["paired"][f"run{run}"] = {
                label: {"a": a, "b": b, **paired(table[a], table[b])}
                for label, a, b in PAIRS
                if a in table and b in table
            }
        all_archs = sorted({a for archs in per_run.values() for a in archs})
        for arch in all_archs:
            series = [per_run[r][arch] for r in sorted(per_run) if arch in per_run[r]]
            if len(series) < 2:
                s_out["consistency"][arch] = {"runs": len(series), "note": "needs >=2 runs"}
                continue
            common = sorted(set.intersection(*(set(x) for x in series)))
            accs = [sum(x[c] == "correct" for c in common) / len(common) for x in series]
            mean = sum(accs) / len(accs)
            s_out["consistency"][arch] = {
                "runs": len(series),
                "cases_in_all_runs": len(common),
                "identical_status_all_runs": round(
                    sum(len({x[c] for x in series}) == 1 for c in common) / len(common), 4
                ),
                "accuracy_per_run": [round(a, 4) for a in accs],
                "accuracy_mean": round(mean, 4),
                "accuracy_min": round(min(accs), 4),
                "accuracy_max": round(max(accs), 4),
                "accuracy_sd": round(math.sqrt(sum((a - mean) ** 2 for a in accs) / len(accs)), 4),
            }
        result["splits"][split] = s_out
    # Call accounting: the pre-campaign dev run 1 ledger plus the campaign ledger.
    pre = Ledger(ROOT / "benchmarks" / "dev_live" / "ledger.json").data
    camp = json.loads(CAMPAIGN.read_text()) if CAMPAIGN.exists() else {}
    result["accounting"] = {"dev_live_run1_ledger": pre, "campaign_ledger": camp}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


def main() -> int:
    r = analyse()
    for split, s in r["splits"].items():
        for run, pairs in s["paired"].items():
            for label, v in pairs.items():
                print(
                    f"{split} {run} {label}: n={v['paired_cases']} "
                    f"{v['a_correct']} vs {v['b_correct']} "
                    f"p={v['mcnemar_exact_p']} {v['conclusion']}"
                )
    print(f"wrote {Path(OUT).relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
