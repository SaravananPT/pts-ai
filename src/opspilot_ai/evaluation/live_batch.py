"""Budgeted, resumable LIVE benchmark campaign (Phase 15, final).

Approved conditions this enforces:

* **Every provider request counts**, including retries and failures. Local calls
  come from ``LLMInvoker.attempts`` (incremented before each HTTP attempt).
  Remote A2A agent calls come from the agents' own counters, returned with each
  result (``SpecialistResult.llm_attempts``), and are logged cumulatively in the
  agent containers for reconciliation. Totals accumulate in a per-run ledger AND
  a campaign ledger keyed by Pacific day (free-tier RPD resets at midnight PT).
* **Hard budgets.** A case starts only if ``run ledger + worst_case <= --budget``,
  ``attempts this invocation + worst_case <= --session-cap`` and (optionally)
  ``today's campaign attempts + worst_case <= --daily-cap``.
* **Incremental and resumable.** A completed case is saved immediately and never
  re-run. A failed case goes to ``failures.jsonl`` (its attempts still count)
  and is retried on resume.
* **Graceful stop** at once on a quota error (429 / RESOURCE_EXHAUSTED), or after
  3 consecutive other provider errors.
* **Interleaved.** Cases run case-major (every architecture on case 1, then case
  2, ...), so the architectures in one run share provider-load conditions.
* **Held-out only when frozen.** ``--split heldout`` refuses unless the freeze
  manifest (``evaluation/freeze.py``) matches the current code and data.

Outputs: dev run 1 is ``benchmarks/dev_live/`` (the historical path, kept); any
other (split, run) is ``benchmarks/live/<split>_run<N>/``.

    OPSPILOT_LLM__MAX_RETRIES=0 uv run python -m opspilot_ai.evaluation.live_batch \
        --split dev --run 1 --archs v5e,router_e5 --budget 702 --session-cap 400
    uv run python -m opspilot_ai.evaluation.live_batch --report-all
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from opspilot_ai.evaluation import hard_cases, hard_cases_v2, hard_cases_v3, heldout_v2
from opspilot_ai.evaluation.devops_catalog import DevOpsCase
from opspilot_ai.evaluation.live_store import LiveResultStore
from opspilot_ai.evaluation.report import aggregate
from opspilot_ai.evaluation.runner import label_outcome, score_diagnosis
from opspilot_ai.evaluation.split_catalog import build_split
from opspilot_ai.schemas.incident import Incident

ROOT = Path(__file__).resolve().parents[3]
LIVE = ROOT / "benchmarks" / "live"
CAMPAIGN = LIVE / "campaign_ledger.json"
# Worst-case provider attempts per case (retries disabled), from each
# architecture's own bound: v4e/v5e profile max_llm_calls=6; v4/v5 historical
# 2 specialists + 2 x (rca + critic) = 6; v2 max_steps=8; v3 2 stages;
# routers = probe (0) + mid + heavy.
WORST_CASE = {
    "llm_single": 1,
    "v2": 8,
    "v3": 2,
    "v4": 6,
    "v5": 6,
    "v4e": 6,
    "v5e": 6,
    "router": 8,
    "router4": 6,
    "router_multi": 8,
    "router_e": 7,
    "router_e5": 7,
}
_SECRETISH = re.compile(r"(key|token|secret|authorization)[=:]\S+", re.IGNORECASE)
_QUOTA = re.compile(r"\b429\b|RESOURCE_EXHAUSTED|RateLimitError|quota", re.IGNORECASE)


# A case that has failed this many times is abandoned (it stays an operational
# failure in end-to-end success) so a deterministic failure cannot loop daily.
MAX_CASE_FAILURES = 3


_SUITES: dict[str, Any] = {
    "heldout2": heldout_v2,
    "hard": hard_cases,
    "hard2": hard_cases_v2,
    "hard3": hard_cases_v3,
}


def cases_for(split: str) -> list[DevOpsCase]:
    """``heldout2`` is the 150-case suite, ``hard``, ``hard2`` and ``hard3`` are 100 hard cases each;
    the others are the Phase-15 splits."""
    suite = _SUITES.get(split)
    return suite.build_cases() if suite else build_split(split)


def failure_counts(out: Path) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    path = out / "failures.jsonl"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                f = json.loads(line)
                counts[(f["arch"], f["case"])] = counts.get((f["arch"], f["case"]), 0) + 1
    return counts


def out_dir(split: str, run: int) -> Path:
    if split == "dev" and run == 1:
        return ROOT / "benchmarks" / "dev_live"
    return LIVE / f"{split}_run{run}"


def pacific_day() -> str:
    return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


class Ledger:
    """Cumulative provider attempts for one (split, run), persisted after every case."""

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


class CampaignLedger:
    """Every live attempt of the final campaign, by Pacific day and by run."""

    def __init__(self, path: Path = CAMPAIGN) -> None:
        self.path = path
        self.data: dict[str, Any] = (
            json.loads(path.read_text())
            if path.exists()
            else {"total_attempts": 0, "total_failed": 0, "by_pacific_day": {}, "by_run": {}}
        )

    def add(self, run_key: str, attempts: int, failed: int) -> None:
        d = self.data
        d["total_attempts"] += attempts
        d["total_failed"] += failed
        day = d["by_pacific_day"].setdefault(pacific_day(), {"attempts": 0, "failed": 0})
        day["attempts"] += attempts
        day["failed"] += failed
        r = d["by_run"].setdefault(run_key, {"attempts": 0, "failed": 0})
        r["attempts"] += attempts
        r["failed"] += failed
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(d, indent=2, sort_keys=True) + "\n")

    def today(self) -> int:
        return int(self.data["by_pacific_day"].get(pacific_day(), {}).get("attempts", 0))


def _sanitize(msg: str) -> str:
    return _SECRETISH.sub(r"\1=<redacted>", msg)[:240]


def _case_log(
    out: Path,
    arch: str,
    case_id: str,
    attempts: int,
    failed: int,
    elapsed: float,
    diag: Any,
    error: str | None,
) -> None:
    """Per-case accounting (retries stay visible even when a case succeeds) and
    the raw diagnosis (hypotheses, rationale, evidence, spans) for audit."""
    rec = {
        "arch": arch,
        "case": case_id,
        "attempts": attempts,
        "failed_attempts": failed,
        "latency_s": round(elapsed, 3),
        "error": error,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with (out / "case_log.jsonl").open("a") as fh:
        fh.write(json.dumps(rec) + "\n")
    if diag is not None and hasattr(diag, "model_dump_json"):
        raw = out / "raw" / arch
        raw.mkdir(parents=True, exist_ok=True)
        (raw / f"{case_id}.json").write_text(diag.model_dump_json(indent=1))


def remote_attempts(diag: Any) -> tuple[int, int]:
    """LLM attempts made by remote A2A agents for this diagnosis (0 for local archs)."""
    spans = getattr(diag, "spans", None) or []
    llm = [s for s in spans if s.get("name") == "agent.llm"]
    return (
        sum(int(s.get("llm_attempts", 0)) for s in llm),
        sum(int(s.get("llm_failed", 0)) for s in llm),
    )


async def run_batch(
    archs: list[str],
    budget: int,
    *,
    split: str = "dev",
    run: int = 1,
    session_cap: int = 10_000,
    daily_cap: int | None = None,
    stop_file: Path | None = None,
) -> int:
    from opspilot_ai.architectures.langchain_model import LLMInvoker
    from opspilot_ai.architectures.registry import build_architecture
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry

    settings = get_settings()
    # Retries are allowed only under the global quota gate, which reserves (and so
    # counts) every attempt; without it, one attempt per logical call.
    if settings.llm.max_retries != 0 and not settings.llm.quota_db:
        print("refusing: set OPSPILOT_LLM__MAX_RETRIES=0, or enable OPSPILOT_LLM__QUOTA_DB")
        return 2
    if settings.llm.max_retries > 2:
        print("refusing: OPSPILOT_LLM__MAX_RETRIES must be <= 2 (bounded backoff)")
        return 2
    unknown = [a for a in archs if a not in WORST_CASE]
    if unknown:
        print(f"refusing: no worst-case bound for {unknown}")
        return 2
    if split == "heldout":
        from opspilot_ai.evaluation.freeze import verify_freeze

        problems = verify_freeze()
        if problems:
            print("refusing held-out run: the freeze manifest does not match:")
            for prob in problems[:20]:
                print("  -", prob)
            return 3
    suite = _SUITES.get(split)
    if suite and suite.DATA_PATH.read_text() != heldout_v2.to_jsonl(suite.build_cases()):
        print(f"refusing: the {split} cases differ from the committed snapshot")
        return 3
    out = out_dir(split, run)
    out.mkdir(parents=True, exist_ok=True)
    store = LiveResultStore(out / "outcomes.jsonl")
    ledger = Ledger(out / "ledger.json")
    campaign = CampaignLedger()
    run_key = f"{split}_run{run}"
    invoker = LLMInvoker.from_settings(settings.llm)
    used_now = 0
    consecutive = 0
    fail_counts = failure_counts(out)
    for case in cases_for(split):  # case-major: interleave the architectures
        for arch_id in archs:
            if stop_file is not None and stop_file.exists():
                print("STOP requested: exiting after the last completed case", flush=True)
                return 0
            telemetry = FixtureTelemetry(case)
            arch = build_architecture(arch_id, telemetry=telemetry, shared_invoker=invoker)
            if store.is_done(arch.name, case.id):
                continue
            if fail_counts.get((arch.name, case.id), 0) >= MAX_CASE_FAILURES:
                continue  # abandoned: reported as an operational failure, not retried
            worst = WORST_CASE[arch_id]
            if ledger.data["attempts"] + worst > budget:
                print(
                    f"BUDGET STOP: run used {ledger.data['attempts']}/{budget}; next needs {worst}"
                )
                return 0
            if used_now + worst > session_cap:
                print(f"SESSION CAP STOP: {used_now} attempts this invocation")
                return 0
            if daily_cap is not None and campaign.today() + worst > daily_cap:
                print(f"DAILY CAP STOP: {campaign.today()} campaign attempts today (Pacific)")
                return 0
            a0, f0 = invoker.attempts, invoker.failed_attempts
            t0 = time.perf_counter()
            error: str | None = None
            diag: Any = None
            try:
                diag = await arch.investigate(
                    Incident(incident_id=f"INC-{case.id}", description=case.symptom_description())
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {_sanitize(str(exc))}"
            if diag is not None and diag.degraded_reason:
                # A rules-only fallback is not an AI result: count it as a failure.
                error, diag = f"Degraded: {_sanitize(diag.degraded_reason)}", None
            elapsed = time.perf_counter() - t0
            attempts, failed = invoker.attempts - a0, invoker.failed_attempts - f0
            if diag is not None:
                ra, rf = remote_attempts(diag)
                attempts, failed = attempts + ra, failed + rf
            ledger.add(attempts, failed)
            campaign.add(run_key, attempts, failed)
            used_now += attempts
            _case_log(out, arch.name, case.id, attempts, failed, elapsed, diag, error)
            if error is None:
                outcome = label_outcome(score_diagnosis(case, diag), arch.name)
                store.append(outcome)
                consecutive = 0
                print(
                    f"  {arch_id:12s} {case.id} {case.incident_class:20s} "
                    f"{outcome.status.value:9s} attempts={attempts} tok={outcome.tokens} "
                    f"{elapsed:.1f}s [run {ledger.data['attempts']}/{budget}, "
                    f"today {campaign.today()}]",
                    flush=True,
                )
                continue
            with (out / "failures.jsonl").open("a") as fh:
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
            fail_counts[(arch.name, case.id)] = fail_counts.get((arch.name, case.id), 0) + 1
            print(f"  ! {arch_id} {case.id} FAILED {error[:140]} attempts={attempts}", flush=True)
            if _QUOTA.search(error):
                print("STOP: provider quota/rate limit reached; resume after the reset")
                return 0
            if consecutive >= 3:
                print("STOP: 3 consecutive provider errors (outage?); resume later")
                return 0
    print(f"run complete: {ledger.data['attempts']}/{budget} attempts", flush=True)
    return 0


def write_report(out: Path | None = None, split: str = "dev") -> dict[str, Any]:
    out = out or out_dir("dev", 1)
    store = LiveResultStore(out / "outcomes.jsonl")
    ledger = Ledger(out / "ledger.json").data
    failures = (
        [json.loads(x) for x in (out / "failures.jsonl").read_text().splitlines() if x.strip()]
        if (out / "failures.jsonl").exists()
        else []
    )
    split_ids = {c.id for c in cases_for(split)}
    report: dict[str, Any] = {
        "kind": f"LIVE real-LLM benchmark, {split} split (resumable; may be partial)",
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
        failed_ids = {f["case"] for f in fails}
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
        first_ok = sum(
            o.status.value == "correct" for o in cells if o.scenario_id not in failed_ids
        )
        report["architectures"][label] = {
            "completed_cases": len(cells),
            "attempted_cases": attempted,
            "of_split_cases": len(split_ids),
            "accuracy_among_completed": s["accuracy"],
            "end_to_end_success": round(correct / attempted, 4) if attempted else None,
            # Operational reliability: a case whose FIRST run hit a provider/auth/
            # timeout failure counts as a failure here even if a later resume
            # completed it. This is what a user calling the system once would see.
            "first_attempt_end_to_end_success": (
                round(first_ok / attempted, 4) if attempted else None
            ),
            "cases_needing_retry": len(failed_ids),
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
            "p99_latency_s": round(lat[int(0.99 * (len(lat) - 1))], 2) if lat else None,
            "summary": {k: s.get(k) for k in keys},
        }
    (out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def all_runs() -> list[tuple[str, int, Path]]:
    runs: list[tuple[str, int, Path]] = []
    if (out_dir("dev", 1) / "outcomes.jsonl").exists():
        runs.append(("dev", 1, out_dir("dev", 1)))
    if LIVE.exists():
        for d in sorted(LIVE.iterdir()):
            m = re.fullmatch(r"(dev|heldout2?|hard[23]?)_run(\d+)", d.name)
            if m and (d / "outcomes.jsonl").exists():
                runs.append((m.group(1), int(m.group(2)), d))
    return runs


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--archs", default="v4e,router_e")
    p.add_argument(
        "--split", choices=("dev", "heldout", "heldout2", "hard", "hard2", "hard3"), default="dev"
    )
    p.add_argument("--run", type=int, default=1)
    p.add_argument("--budget", type=int, default=300, help="max attempts for this (split, run)")
    p.add_argument("--session-cap", type=int, default=10_000, help="max attempts this invocation")
    p.add_argument("--daily-cap", type=int, default=None, help="max campaign attempts per PT day")
    p.add_argument("--report", action="store_true")
    p.add_argument("--report-all", action="store_true")
    a = p.parse_args()
    if a.report:
        print(json.dumps(write_report(out_dir(a.split, a.run), a.split), indent=1)[:5000])
        return 0
    if a.report_all:
        for split, _run, d in all_runs():
            write_report(d, split)
            print(f"report: {d.relative_to(ROOT)}")
        return 0
    return asyncio.run(
        run_batch(
            a.archs.split(","),
            a.budget,
            split=a.split,
            run=a.run,
            session_cap=a.session_cap,
            daily_cap=a.daily_cap,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
