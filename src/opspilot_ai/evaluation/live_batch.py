"""Budgeted, resumable LIVE benchmark batch on the dev split (Phase 15).

Approved conditions this enforces:

* **Every provider request counts**, including retries and failures. The count
  comes from ``LLMInvoker.attempts``, which is incremented before each HTTP
  attempt, so it is not a success-only estimate. It accumulates in a persistent
  ledger across runs and resumes.
* **Hard budget.** A case starts only if ``ledger + worst_case`` stays within the
  budget. Worst cases: v4e 6 (profile ``max_llm_calls``); router_e 7 (1 mid + 6
  heavy).
* **Incremental and resumable.** A completed case is saved immediately and never
  re-run. A failed case is saved to ``failures.jsonl`` and is retried on resume,
  and its attempts still count against the budget.
* **Graceful stop** after 2 consecutive provider errors (quota or outage).
* The dev split only. The held-out split is never touched.

The report gives BOTH accuracy among completed cases AND end-to-end success over
all attempted cases. Operational failures (provider, timeout, authentication)
count as failures in the latter; they are not excluded.

    OPSPILOT_LLM__MAX_RETRIES=0 uv run python -m opspilot_ai.evaluation.live_batch \
        --archs v4e,router_e --budget 300
    uv run python -m opspilot_ai.evaluation.live_batch --report
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from opspilot_ai.evaluation.live_store import LiveResultStore
from opspilot_ai.evaluation.report import aggregate
from opspilot_ai.evaluation.runner import label_outcome, score_diagnosis
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.schemas.incident import Incident

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "benchmarks" / "dev_live"
WORST_CASE = {"v4e": 6, "router_e": 7, "v5e": 6, "router_e5": 7}
_SECRETISH = re.compile(r"(key|token|secret|authorization)[=:]\S+", re.IGNORECASE)


class Ledger:
    """Cumulative provider attempts for this batch, persisted after every case."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = (
            json.loads(path.read_text())
            if path.exists()
            else {"attempts": 0, "failed_attempts": 0, "cases_started": 0}
        )

    def add(self, attempts: int, failed: int) -> None:
        self.data["attempts"] += attempts
        self.data["failed_attempts"] += failed
        self.data["cases_started"] += 1
        self.path.write_text(json.dumps(self.data, indent=2) + "\n")


def _sanitize(msg: str) -> str:
    return _SECRETISH.sub(r"\1=<redacted>", msg)[:240]


async def run_batch(archs: list[str], budget: int) -> int:
    from opspilot_ai.architectures.langchain_model import LLMInvoker
    from opspilot_ai.architectures.registry import build_architecture
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry

    settings = get_settings()
    if settings.llm.max_retries != 0:
        print("refusing: set OPSPILOT_LLM__MAX_RETRIES=0 (one attempt per logical call)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    store = LiveResultStore(OUT / "outcomes.jsonl")
    ledger = Ledger(OUT / "ledger.json")
    invoker = LLMInvoker.from_settings(settings.llm)
    cases = build_split("dev")
    consecutive = 0
    for arch_id in archs:
        for case in cases:
            telemetry = FixtureTelemetry(case)
            arch = build_architecture(arch_id, telemetry=telemetry, shared_invoker=invoker)
            if store.is_done(arch.name, case.id):
                continue
            worst = WORST_CASE[arch_id]
            if ledger.data["attempts"] + worst > budget:
                print(
                    f"BUDGET STOP: {ledger.data['attempts']} attempts used; "
                    f"next case may need {worst}"
                )
                return 0
            a0, f0 = invoker.attempts, invoker.failed_attempts
            t0 = time.perf_counter()
            error: str | None = None
            try:
                diag = await arch.investigate(
                    Incident(incident_id=f"INC-{case.id}", description=case.symptom_description())
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {_sanitize(str(exc))}"
            elapsed = time.perf_counter() - t0
            attempts, failed = invoker.attempts - a0, invoker.failed_attempts - f0
            ledger.add(attempts, failed)
            if error is None:
                outcome = label_outcome(score_diagnosis(case, diag), arch.name)
                store.append(outcome)
                consecutive = 0
                print(
                    f"  {arch_id:8s} {case.id} {case.incident_class:20s} {outcome.status.value:9s} "
                    f"attempts={attempts} tok={outcome.tokens} {elapsed:.1f}s "
                    f"[ledger {ledger.data['attempts']}/{budget}]"
                )
            else:
                with (OUT / "failures.jsonl").open("a") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "arch": arch.name,
                                "case": case.id,
                                "family": case.incident_class,
                                "error": error,
                                "attempts": attempts,
                                "failed_attempts": failed,
                                "latency_s": round(elapsed, 2),
                                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            }
                        )
                        + "\n"
                    )
                consecutive += 1
                print(f"  ! {arch_id} {case.id} FAILED {error[:120]} attempts={attempts}")
                if consecutive >= 2:
                    print("STOP: 2 consecutive provider errors (quota or outage); resume later")
                    return 0
    print(f"batch complete: {ledger.data['attempts']}/{budget} attempts")
    return 0


def write_report() -> dict[str, Any]:
    store = LiveResultStore(OUT / "outcomes.jsonl")
    ledger = Ledger(OUT / "ledger.json").data
    failures = (
        [json.loads(x) for x in (OUT / "failures.jsonl").read_text().splitlines() if x.strip()]
        if (OUT / "failures.jsonl").exists()
        else []
    )
    dev_ids = {c.id for c in build_split("dev")}
    report: dict[str, Any] = {
        "kind": "LIVE real-LLM benchmark, dev split (resumable; may be partial)",
        "ledger": ledger,
        "architectures": {},
    }
    for label in store.architectures():
        cells = store.for_arch(label)
        s = aggregate(label, cells, repeats=1).model_dump()
        fails = [f for f in failures if f["arch"] == label]
        # A case that failed and later succeeded counts once, as its final result.
        done_ids = {o.scenario_id for o in cells}
        open_failures = {f["case"] for f in fails if f["case"] not in done_ids}
        attempted = len(done_ids) + len(open_failures)
        correct = sum(o.status.value == "correct" for o in cells)
        keys = (
            "accuracy", "accuracy_ci", "known_accuracy", "unseen_accuracy", "false_positives",
            "healthy_count", "coverage", "accuracy_when_answered", "abstention_breakdown",
            "evidence_correctness", "evidence_grounded_rate", "citation_validity", "ece",
            "brier", "unsafe_remediations_v2", "remediation_premise_errors", "per_class_accuracy",
            "mean_latency_ms", "total_cost_usd", "mean_tokens", "mean_llm_calls",
        )  # fmt: skip
        lat = sorted(o.latency_s for o in cells)
        report["architectures"][label] = {
            "completed_cases": len(cells),
            "attempted_cases": attempted,
            "of_dev_cases": len(dev_ids),
            "accuracy_among_completed": s["accuracy"],
            "end_to_end_success": round(correct / attempted, 4) if attempted else None,
            # Operational reliability: a case whose FIRST run hit a provider/auth/
            # timeout failure counts as a failure here even if a later resume
            # completed it. This is what a user calling the system once would see.
            "first_attempt_end_to_end_success": (
                round(
                    sum(
                        o.status.value == "correct"
                        for o in cells
                        if o.scenario_id not in {f["case"] for f in fails}
                    )
                    / attempted,
                    4,
                )
                if attempted
                else None
            ),
            "cases_needing_retry": len({f["case"] for f in fails}),
            "case_runs": len(cells) + len(fails),
            "operational_failure_rate_per_run": (
                round(len(fails) / (len(cells) + len(fails)), 4) if cells or fails else None
            ),
            "operational_failures_open": len(open_failures),
            "failure_events_total": len(fails),
            "failure_types": sorted({f["error"].split(":")[0] for f in fails}),
            "total_tokens": sum(o.tokens for o in cells),
            "p50_latency_s": round(lat[len(lat) // 2], 2) if lat else None,
            "p95_latency_s": round(lat[int(0.95 * (len(lat) - 1))], 2) if lat else None,
            "summary": {k: s.get(k) for k in keys},
        }
    (OUT / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--archs", default="v4e,router_e")
    p.add_argument("--budget", type=int, default=300)
    p.add_argument("--report", action="store_true")
    a = p.parse_args()
    if a.report:
        print(json.dumps(write_report(), indent=1)[:5000])
        return 0
    return asyncio.run(run_batch(a.archs.split(","), a.budget))


if __name__ == "__main__":
    raise SystemExit(main())
