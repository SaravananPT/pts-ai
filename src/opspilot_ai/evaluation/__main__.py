"""Run the benchmark: ``python -m opspilot_ai.evaluation [--architecture v1]``.

For each scenario: restart the stack (fresh metrics), inject the fault, drive
traffic, run the architecture, and score the diagnosis against ground truth.
V1 makes no LLM calls, so this run is free.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from uuid import uuid4

from opspilot_ai.architectures.registry import build_architecture
from opspilot_ai.evaluation.challenge_catalog import build_challenge_suite
from opspilot_ai.evaluation.devops_catalog import (
    DevOpsCase,
    FixtureTelemetry,
    build_catalog,
    stratified_subset,
)
from opspilot_ai.evaluation.harness import SimHarness
from opspilot_ai.evaluation.live_store import LiveResultStore
from opspilot_ai.evaluation.production_catalog import build_production_suite
from opspilot_ai.evaluation.runner import (
    OutcomeStatus,
    ScenarioOutcome,
    error_outcome,
    label_outcome,
    score_diagnosis,
)
from opspilot_ai.evaluation.scenarios import (
    HELD_OUT_SCENARIOS_DIR,
    Scenario,
    load_scenarios,
)
from opspilot_ai.schemas.incident import Incident

_ENTRY = "api-gateway"


def load_suite(suite: str) -> list[Scenario]:
    """Select the LIVE-SIM scenario set to benchmark against.

    core     — the original hand-authored suite (unchanged).
    held-out — hand-authored harder signature incidents (simulation/scenarios/held_out).

    The `devops` suite is an OFFLINE fixture set handled separately (run_devops).
    """
    core = load_scenarios()
    held = load_scenarios(HELD_OUT_SCENARIOS_DIR) if HELD_OUT_SCENARIOS_DIR.exists() else []
    return {"core": core, "held-out": held}.get(suite, core)


async def run_devops(
    architecture: str,
    repeats: int,
    count: int,
    seed: int,
    shared_invoker: object | None = None,
    cases: list[DevOpsCase] | None = None,
    label: str = "devops",
    store: LiveResultStore | None = None,
    stop_after_consecutive_errors: int = 4,
) -> list[ScenarioOutcome]:
    """Offline evaluation over an offline fixture catalog (no Docker).

    Each case injects synthetic metrics + logs via a FixtureTelemetry; the
    architecture runs unchanged. V1 (deterministic, no LLM) runs all cases for
    free; V2/V3/V4 make LLM calls. A single shared_invoker is reused across every
    case so rate limiting is process-wide (P11-11). ``cases`` lets the caller pass
    ONE pre-built set so every architecture is scored on the identical incidents.

    When ``store`` is given (``--resume``): skip cells already persisted, persist
    each SUCCESSFUL cell the moment it completes, and — because a run can hit the
    daily quota (429) mid-way — stop this architecture after
    ``stop_after_consecutive_errors`` consecutive provider failures so the quota
    is not hammered; the un-run cells remain for the next resume."""
    if cases is None:
        cases = build_catalog(count, seed=seed)
    print(f"suite='{label}' ({len(cases)} offline cases)")
    outcomes: list[ScenarioOutcome] = []
    run_id = uuid4().hex[:8]
    counter = 0
    consecutive_errors = 0
    for _rep in range(repeats):
        for case in cases:
            counter += 1
            telemetry = FixtureTelemetry(case)
            arch = build_architecture(
                architecture, telemetry=telemetry, shared_invoker=shared_invoker
            )
            # Phase 15 fix: the store is keyed by the architecture LABEL
            # (``arch.name``, e.g. "v1_deterministic"), not the CLI id ("v1").
            # Checking the CLI id never matched, so --resume repeated (and re-billed)
            # already-completed cells for every arch whose id != label.
            if store is not None and store.is_done(arch.name, case.id):
                continue  # already completed on a previous run — do not repeat
            incident = Incident(
                incident_id=f"INC-{run_id}-{counter:04d}",
                description=case.symptom_description(),
                affected_services=[_ENTRY],
            )
            t0 = time.perf_counter()
            try:
                diagnosis = await arch.investigate(incident)
            except Exception as exc:
                print(f"  ! {case.id} failed ({type(exc).__name__}); provider_error")
                # NOT persisted — retried on the next resume (e.g. after quota reset).
                outcomes.append(
                    error_outcome(
                        case,
                        architecture,
                        OutcomeStatus.PROVIDER_ERROR,
                        latency_s=time.perf_counter() - t0,
                    )
                )
                consecutive_errors += 1
                if store is not None and consecutive_errors >= stop_after_consecutive_errors:
                    print(
                        f"  ⏸ stopping {architecture}: {consecutive_errors} consecutive provider "
                        f"errors (daily quota likely exhausted); resume later to continue."
                    )
                    return outcomes
                continue
            consecutive_errors = 0
            outcome = label_outcome(score_diagnosis(case, diagnosis), arch.name)
            outcomes.append(outcome)
            if store is not None:
                store.append(outcome)  # persist immediately so progress survives
    return outcomes


async def run(
    architecture: str,
    repeats: int = 1,
    scenarios: list[Scenario] | None = None,
    shared_invoker: object | None = None,
) -> list[ScenarioOutcome]:
    arch = build_architecture(architecture, shared_invoker=shared_invoker)
    harness = SimHarness()
    if scenarios is None:
        scenarios = load_scenarios()
    outcomes: list[ScenarioOutcome] = []

    # A unique id per benchmark run; combined with a per-cell counter it yields a
    # distinct, anonymized incident id for every cell. That id is also the V4
    # checkpoint thread_id, so repeated trials never resume a prior cell's state
    # (P1-11) — and it leaks nothing about the root cause (P1-9).
    run_id = uuid4().hex[:8]
    counter = 0

    for rep in range(repeats):
        for scenario in scenarios:
            counter += 1
            incident_id = f"INC-{run_id}-{counter:03d}"
            tag = f" (run {rep + 1}/{repeats})" if repeats > 1 else ""
            print(f"\n▶ {scenario.id} ({scenario.difficulty}) [{incident_id}]{tag}")
            harness.restart()
            if not harness.wait_healthy():
                print("  !! services not healthy; recording as infra_error")
                outcomes.append(error_outcome(scenario, architecture, OutcomeStatus.INFRA_ERROR))
                continue
            harness.clear_faults()
            harness.inject(scenario)
            harness.drive(scenario)

            # P1-9: hand the architecture an anonymized id and a symptom-only
            # description — never the scenario's answer-bearing title/id.
            incident = Incident(
                incident_id=incident_id,
                description=scenario.symptom_description(),
                affected_services=[scenario.drive.target],
            )
            t0 = time.perf_counter()
            try:
                diagnosis = await arch.investigate(incident)
            except Exception as exc:  # a provider failure is not a wrong answer
                # Wall-clock latency IS observable on failure; token/cost are not
                # (the architecture re-raised) and are marked unavailable (P12-7).
                print(f"  ! cell failed ({type(exc).__name__}); recording as provider_error")
                outcomes.append(
                    error_outcome(
                        scenario,
                        architecture,
                        OutcomeStatus.PROVIDER_ERROR,
                        latency_s=time.perf_counter() - t0,
                    )
                )
                continue
            finally:
                harness.clear_faults()

            outcome = score_diagnosis(scenario, diagnosis)
            outcomes.append(outcome)
            mark = {"correct": "✓", "incorrect": "✗", "abstained": "∅"}.get(outcome.status, "?")
            print(
                f"  {mark} [{outcome.status}] predicted "
                f"{outcome.predicted_service}/{outcome.predicted_fault} "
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
    attempted = [o for o in outcomes if o.attempted]
    a = len(attempted)
    correct = sum(o.correct for o in attempted)
    svc = sum(o.service_correct for o in attempted)
    topk = sum(o.service_in_topk for o in attempted)
    avg_latency = sum(o.latency_s for o in attempted) / a if a else 0.0
    total_cost = sum(o.cost_usd for o in attempted)
    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    print(f"\n=== {label}: {n} cells ({a} attempted) ===")
    pct = f"({correct / a:.0%})" if a else "(n/a)"
    print(f"  full root-cause accuracy : {correct}/{a} {pct}")
    print(f"  service accuracy (top-1) : {svc}/{a}")
    print(f"  service in top-k         : {topk}/{a}")
    print(f"  avg diagnose latency     : {avg_latency * 1000:.0f} ms")
    print(f"  total LLM cost           : ${total_cost:.6f}")
    print(f"  outcome breakdown        : {counts}")

    # Phase-13 slices: known vs unseen, false positives, evidence, remediation.
    def _acc(cells: list[ScenarioOutcome]) -> str:
        att = [c for c in cells if c.attempted]
        if not att:
            return "n/a"
        c = sum(o.correct for o in att)
        return f"{c}/{len(att)} ({c / len(att):.0%})"

    known = [o for o in attempted if o.known and not o.expected_healthy]
    unseen = [o for o in attempted if not o.known and not o.expected_healthy]
    healthy = [o for o in attempted if o.expected_healthy]
    predicted = [o for o in attempted if not o.expected_healthy and o.predicted_service]
    if unseen:
        print(f"  known vs unseen accuracy : known {_acc(known)} | unseen {_acc(unseen)}")
    if healthy:
        fp = sum(o.false_positive for o in healthy)
        print(f"  healthy false-positive   : {fp}/{len(healthy)} ({fp / len(healthy):.0%})")
    if predicted:
        ec = sum(o.evidence_correct for o in predicted)
        print(f"  evidence supports diag.  : {ec}/{len(predicted)} ({ec / len(predicted):.0%})")
    unsafe = sum(1 for o in attempted if o.remediation_eligible and not o.remediation_safe)
    elig = sum(1 for o in attempted if o.remediation_eligible)
    print(f"  remediation eligible/safe: {elig} eligible, {unsafe} UNSAFE")
    # Raw vs validated accuracy (P11-6).
    validated = [o for o in attempted if o.diagnosis_validated]
    if validated:
        vc = sum(o.correct for o in validated)
        print(f"  validated accuracy       : {vc}/{len(validated)} ({vc / len(validated):.0%})")
    # Completion + failed-call metrics, separate from success accuracy (P11-12).
    failed = [o for o in outcomes if not o.attempted]
    print(f"  completion rate          : {a}/{n} ({a / n:.0%})")
    if failed:
        fl = sum(o.latency_s for o in failed) / len(failed) * 1000
        # Only sum token/cost from failed cells whose instrumentation is complete;
        # for the rest the usage is unavailable (n/a), not a measured zero (P12-7).
        measured = [o for o in failed if o.instrumentation_complete]
        if measured:
            ft = sum(o.tokens for o in measured)
            tok = f"{ft}" + (
                f" (+{len(failed) - len(measured)} n/a)" if len(measured) < len(failed) else ""
            )
        else:
            tok = "n/a (usage unavailable after failure)"
        print(f"  failed-call mean latency : {fl:.0f} ms | partial tokens: {tok}")
    # Per-class accuracy — a win on hard classes must not be averaged away.
    per_class: dict[str, list[int]] = {}
    for o in attempted:
        per_class.setdefault(o.incident_class, []).append(1 if o.correct else 0)
    if len(per_class) > 1:
        print("  accuracy by class        :")
        for cls, vals in sorted(per_class.items()):
            print(f"      {cls:22} {sum(vals)}/{len(vals)} ({sum(vals) / len(vals):.0%})")


# Fair stratified comparison set: deterministic (V1, V1+log-rules), single agent,
# sequential, LangGraph, and both routers — all on the SAME subset.
_ALL = ["v1", "v1_log_rules", "llm_single", "v2", "v3", "v4", "v5", "router", "router_multi"]


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot AI architecture benchmark.")
    parser.add_argument(
        "--architecture", default="v1", help="architecture id, or 'all' for every one"
    )
    parser.add_argument("--repeats", type=int, default=1, help="runs per scenario (variance)")
    parser.add_argument(
        "--suite",
        default="core",
        choices=["core", "held-out", "devops", "challenge", "production", "dev", "heldout"],
        help="core/held-out = live sim; devops = historical signature catalog "
        "(reference); challenge = offline held-out hard suite; production = "
        "behavioural catalog (known+unseen mechanisms, conflicting/multi-cause/healthy)",
    )
    parser.add_argument("--count", type=int, default=100, help="devops catalog size")
    parser.add_argument("--seed", type=int, default=2026, help="devops catalog seed")
    parser.add_argument(
        "--stratify",
        type=int,
        default=0,
        help="devops only: run a class-balanced subset of N cases per incident class "
        "(the SAME subset for every architecture); 0 = full catalog",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="offline suites: persist each completed cell to "
        "benchmarks/<suite>_live/outcomes.jsonl and skip cells already done, so a "
        "quota-limited live run (500 RPD) can resume without repeating work. "
        "Writes benchmarks/<suite>_live.json (report.json is left untouched).",
    )
    args = parser.parse_args()

    from pathlib import Path

    from opspilot_ai.architectures.langchain_model import LLMInvoker
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.report import BenchmarkReport, aggregate, render_markdown
    from opspilot_ai.observability import configure_observability

    configure_observability(get_settings())

    offline_suites = ("devops", "challenge", "production", "dev", "heldout")
    scenarios = None if args.suite in offline_suites else load_suite(args.suite)
    if scenarios is not None:
        print(f"suite='{args.suite}' ({len(scenarios)} scenarios)")

    # P11-11: ONE shared invoker (and rate limiter) for the whole run, reused by
    # every architecture and every cell — not recreated per build.
    shared_invoker = LLMInvoker.from_settings(get_settings().llm)

    # Prepare ONE identical (optionally stratified) devops case set up front so
    # every architecture is scored on exactly the same incidents.
    devops_cases: list[DevOpsCase] | None = None
    if args.suite == "devops":
        devops_cases = build_catalog(args.count, seed=args.seed)
        if args.stratify > 0:
            devops_cases = stratified_subset(devops_cases, args.stratify, seed=args.seed)
            classes = sorted({c.incident_class for c in devops_cases})
            print(
                f"stratified subset: {args.stratify}/class x {len(classes)} classes "
                f"= {len(devops_cases)} cases (identical for every architecture)"
            )
    elif args.suite == "challenge":
        # The held-out hard suite is a fixed, hand-authored set (already balanced
        # across its four families); the SAME set runs against every architecture.
        devops_cases = build_challenge_suite()
    elif args.suite == "production":
        # The behavioural production catalogue — same set for every architecture.
        devops_cases = build_production_suite()
    elif args.suite in ("dev", "heldout"):
        # Phase 15 splits: tune on `dev`, report on the frozen `heldout` only.
        from opspilot_ai.evaluation.split_catalog import build_split

        devops_cases = build_split(args.suite)

    # Resumable store (quota-limited live runs). Persists per-cell outcomes to a
    # suite-specific file so interrupted runs continue without repeating work.
    store: LiveResultStore | None = None
    if args.resume:
        if args.suite not in offline_suites:
            parser.error("--resume is only supported for offline suites")
        store = LiveResultStore(Path("benchmarks") / f"{args.suite}_live" / "outcomes.jsonl")
        print(f"resume: {store.path} ({len(store)} cells, {len(store.architectures())} archs done)")

    names = _ALL if args.architecture == "all" else [args.architecture]
    report = BenchmarkReport()
    for name in names:
        if args.suite in offline_suites:
            ran = asyncio.run(
                run_devops(
                    name,
                    args.repeats,
                    args.count,
                    args.seed,
                    shared_invoker,
                    devops_cases,
                    label=args.suite,
                    store=store,
                )
            )
        else:
            ran = asyncio.run(run(name, args.repeats, scenarios, shared_invoker))
        _report(ran, name)
        if store is None:
            report.summaries.append(aggregate(name, ran, repeats=args.repeats))

    # Resume mode: aggregate from the DURABLE store keyed by the ACTUAL architecture
    # label (``Architecture.name``, e.g. "v3_sequential"), so the combined report
    # captures every stage's progress regardless of the CLI id used to launch it.
    if store is not None:
        for label in store.architectures():
            report.summaries.append(aggregate(label, store.for_arch(label), repeats=args.repeats))

    print("\n" + render_markdown(report))
    # A resumed/live run writes a SEPARATE report so the historical report.json
    # (devops, backing the dashboard drift check) is never overwritten.
    out = Path("benchmarks") / (f"{args.suite}_live.json" if store is not None else "report.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(report.model_dump_json(indent=2))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
