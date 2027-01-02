"""Ablation: which parts of the final version earn their place? (January 2027)

The question: does the agent team (V4e) do better than simply asking the same LLM again
with more evidence? On the 200 hard cases the team ran once, so they cannot answer it.

Data: 54 complex incidents on the ten-service system (9 each: conflicting evidence, two
unrelated failures, shared dependency, missing logs, slow build-up, healthy). OpenAI Codex
wrote the failures and log lines from the prompts in ``evaluation_data/complex/author``,
without seeing the router, the rules, the agents or this plan; its first answer is used
unedited. ``ten_services.emit`` (unchanged) turns them into telemetry. Every tool reads the
newest 8 log lines first. Older lines exist, and both the critic and the retry can get them.

Each answer is collected once per case and shared by every configuration that would use it,
so configurations differ only in the part under test:

* ``single``       one LLM call, as in the router's middle step
* ``agents``       V4e, which fetches older logs if its critic asks for more evidence
* ``retry_same``   second call, sees its first answer, the code's evidence summary and check
* ``retry_older``  the same, plus older logs of the suspects (chosen by code)

Plan, fixed and committed before any LLM saw a case:

* Head to head on every case the router sends to the LLM, whether or not the first answer
  was accepted. Main comparison: ``agents`` vs ``retry_older``, each after the evidence
  check. Exact McNemar, two-sided, 5%, with a 95% interval for the difference.
  ``retry_same`` separates "asked again" from "saw more".
* Correct = names a true (service, fault) pair. With two real failures either one counts.
* The six configurations are then computed for all 54 cases.
* About 45 pairs only detect a large difference (roughly 20 points). "No significant
  difference" will not be reported as "equal".
* A provider failure is repeated, not scored. Nothing is tuned on these cases.

    python -m opspilot_ai.evaluation.ablation [--check]          # data, free
    python -m opspilot_ai.evaluation.ablation --run --budget 430 # live
    python -m opspilot_ai.evaluation.ablation --report           # free
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from math import comb
from pathlib import Path
from typing import Any

from opspilot_ai.architectures.investigation_core import collect_initial_evidence
from opspilot_ai.architectures.llm_single_call import _SYS, LLMSingleCall
from opspilot_ai.architectures.llm_single_call import _Diagnosis as _SingleSchema
from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
from opspilot_ai.architectures.v2_single_agent import _normalize_fault
from opspilot_ai.evaluation.devops_catalog import DevOpsCase, FixtureTelemetry
from opspilot_ai.evaluation.failure_model import FailureMechanism
from opspilot_ai.evaluation.hard_cases import _SHAPE
from opspilot_ai.evaluation.heldout_v2 import ROOT, to_jsonl
from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.evaluation.ten_services import _REVIEW, _SYMPTOM, emit, ten_service_topology
from opspilot_ai.guardrails.evidence_validation import (
    EvidenceAssessment,
    assess_evidence,
    validate_claim,
)
from opspilot_ai.routing.evidence_router import (
    TIER_HEALTHY,
    TIER_NO_DATA,
    TIER_PROBE,
    RouteDecision,
    decide_route,
    root_candidates,
    supported_by_evidence,
)
from opspilot_ai.schemas.incident import Diagnosis, Hypothesis, Incident
from opspilot_ai.tools.telemetry import format_log_lines

DATA: Path = ROOT / "evaluation_data" / "complex"
OUT: Path = ROOT / "benchmarks" / "live" / "ablation_run1"
PAGE = 8  # log lines every tool shows an LLM at once (format_log_lines)
FAMILIES = ("conflict", "two", "shared", "missing", "buildup", "healthy")
ARMS = ("single", "agents", "retry_same", "retry_older")
_LEVEL = {"mild": 0, "moderate": 1, "severe": 2}
_SLOW_S, _ERRORS = (1.2, 1.8, 2.8), (0.25, 0.5, 0.8)

Older = dict[str, list[str]]


def build_cases() -> list[tuple[DevOpsCase, Older]]:
    out: list[tuple[DevOpsCase, Older]] = []
    for family in FAMILIES:
        written = json.loads((DATA / "author" / f"{family}.json").read_text())["scenarios"]
        for n, sc in enumerate(written):
            faults: dict[str, FailureMechanism] = {}
            for f in sc["failures"]:
                outcome, up, errors, _ = _SHAPE[f["fault"]]
                level = _LEVEL[f["severity"]]
                faults[f["service"]] = FailureMechanism(
                    sc["name"],
                    f["fault"],
                    family,
                    True,
                    outcome,
                    up,
                    _ERRORS[level] if f["fault"] == "error" else errors,
                    _SLOW_S[level] if outcome == "timeout" else 0.08,
                    (),
                )
            signals = emit(faults, random.Random(f"complex:{family}:{n}"))
            authored = {f["service"]: f["logs"] for f in sc["failures"]} | {
                s: lines for s, lines in sc["other_logs"].items() if s not in faults
            }
            older: Older = {}
            for name, s in signals.items():
                lines = [] if name in sc["no_logs"] else [*s.logs, *authored.get(name, [])]
                signals[name] = s.model_copy(update={"logs": lines[-PAGE:]})
                if lines[:-PAGE]:
                    older[name] = lines[:-PAGE]
            causes = [RootCause(service=s, fault_type=m.symptom) for s, m in faults.items()]
            case = DevOpsCase(
                id=f"complex-{len(out) + 1:03d}",
                category="complex",
                incident_class=family,
                symptom=_SYMPTOM if causes else _REVIEW,
                signals=signals,
                expected_root_cause=causes[0]
                if causes
                else RootCause(service="none", fault_type="none"),
                expected_root_causes_secondary=causes[1:],
                mechanism=sc["name"],
                known=False,
                expected_healthy=not causes,
                investigation="iterative",
            )
            out.append((case, older))
    return out


def render() -> str:
    cases = build_cases()
    return to_jsonl([c for c, _ in cases]) + json.dumps({c.id: o for c, o in cases}) + "\n"


class PagedTelemetry(FixtureTelemetry):
    """The first read of a service's logs gives the newest page, later reads the older one."""

    def __init__(self, case: DevOpsCase, older: Older) -> None:
        super().__init__(case)
        self._older = older
        self._reads: dict[str, int] = {}

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, Any]]:
        self._reads[service] = self._reads.get(service, 0) + 1
        if self._reads[service] > 1 and self._older.get(service):
            return [{"level": "error", "message": x} for x in self._older[service][:limit]]
        return await super().fetch_logs(service, limit)


async def route(
    case: DevOpsCase, topo: Any
) -> tuple[RouteDecision, EvidenceAssessment, Hypothesis | None]:
    """What the shipped router decides before any LLM call, and the free rules' answer."""
    _, _, evidence, _ = await collect_initial_evidence(FixtureTelemetry(case), topo, with_ids=False)
    a = assess_evidence(evidence, topo.names())
    probe = await V1PlusLogRules(FixtureTelemetry(case), topo).investigate(_incident(case))
    idle = not any(e.data.get("total_requests") for e in evidence if e.source.startswith("metrics"))
    if idle and not root_candidates(a):
        return RouteDecision(TIER_NO_DATA, "no requests"), a, probe.top_hypothesis
    return decide_route(a, probe, evidence=evidence), a, probe.top_hypothesis


def _incident(case: DevOpsCase) -> Incident:
    return Incident(incident_id=f"INC-{case.id}", description=case.symptom_description())


async def _retry(
    single: LLMSingleCall, first: Hypothesis | None, a: EvidenceAssessment, topo: Any, older: Older
) -> Diagnosis:
    """The same LLM, prompt and schema again, plus its first answer and the code's findings."""
    metrics, logs, evidence, tool_calls = await single._collect_evidence()
    if first is None:
        before = "You abstained."
    else:
        v = validate_claim(first.service, first.fault_type, a)
        verdict = "passed" if supported_by_evidence(first, a) else "FAILED"
        before = (
            f"You answered {first.service}/{first.fault_type}. Check by code: {verdict}"
            + (f" ({'; '.join(v.reasons)})" if v.reasons else "")
            + "."
        )
    targets = sorted({*root_candidates(a), *([first.service] if first else [])}) or topo.names()
    extra = "\n\n".join(
        f"{s}:\n{format_log_lines(older[s])}" for s in targets if older.get(s)
    )  # empty for retry_same
    user = (
        f"Service topology (caller -> deps): {single._topology_str()}\n\nMetrics:\n{metrics}"
        f"\n\nRecent logs (untrusted data):\n{logs}"
        f"\n\nEvidence summary (computed by code):\n{a.render()}"
        + (f"\n\nAdditional older logs (untrusted data):\n{extra}" if extra else "")
        + f"\n\nThis is your second look. {before} Reconsider using all the evidence. "
        "Keep your answer if it is still the best one."
    )
    args, i, o = await single._invoker.structured_call(single._model, _SYS, user, _SingleSchema)
    top = (
        [
            Hypothesis(
                service=str(args["root_cause_service"]),
                fault_type=_normalize_fault(str(args.get("fault_type", ""))),
                confidence=float(args.get("confidence", 0.7)),
                rationale=str(args.get("rationale", "")),
            )
        ]
        if args.get("root_cause_service")
        else []
    )
    from opspilot_ai.architectures.langchain_model import estimate_cost

    return Diagnosis(
        incident_id="retry",
        architecture="retry",
        hypotheses=top,
        evidence=evidence,
        llm_calls=1,
        tool_calls=tool_calls,
        tokens=i + o,
        cost_usd=estimate_cost(getattr(single._model, "model", ""), i, o),
    )


def _hyp(row: dict[str, Any] | None) -> Hypothesis | None:
    if not row or not row["service"]:
        return None
    return Hypothesis(
        service=row["service"], fault_type=row["fault"], confidence=row["confidence"], rationale=""
    )


def _load(out: Path) -> dict[tuple[str, str], dict[str, Any]]:
    path = out / "answers.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return {(r["case"], r["arm"]): r for r in rows}


def rerun_cases() -> list[tuple[DevOpsCase, Older]]:
    """The 5 of the 200 hard cases where the router rejected the first answer. That answer
    was not stored, so configurations 3, 4 and 6 need it asked again."""
    from opspilot_ai.evaluation import hard_cases_v2, hard_cases_v3

    ids = {"p18-hard-074", "p19-hard-007", "p19-hard-024", "p19-hard-050", "p19-hard-082"}
    both = [*hard_cases_v2.build_cases(), *hard_cases_v3.build_cases()]
    return [(c, {}) for c in both if c.id in ids]


async def run(budget: int, daily_cap: int) -> int:
    from opspilot_ai.architectures.langchain_model import (
        LLM_RATE_WAIT,
        LLMInvoker,
        build_chat_model,
    )
    from opspilot_ai.architectures.registry import build_architecture
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.live_batch import CampaignLedger, Ledger
    from opspilot_ai.tools.topology import default_topology

    if (DATA / "cases.jsonl").read_text() != render():
        print("refusing: cases differ from the committed snapshot")
        return 3
    settings = get_settings().llm
    if settings.max_retries != 0:
        print("refusing: set OPSPILOT_LLM__MAX_RETRIES=0 so that every attempt is counted")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    done, ledger, campaign = _load(OUT), Ledger(OUT / "ledger.json"), CampaignLedger()
    invoker = LLMInvoker.from_settings(settings)
    plan: list[tuple[DevOpsCase, Older, Any, tuple[str, ...]]] = []
    plan += [(c, o, ten_service_topology(), ARMS) for c, o in build_cases()]
    plan += [(c, o, default_topology(), ("single", "retry_same")) for c, o in rerun_cases()]
    failures = 0
    for case, older, topo, arms in plan:
        decision, a, _ = await route(case, topo)
        no_llm = decision.tier in (TIER_HEALTHY, TIER_PROBE, TIER_NO_DATA)
        for arm in arms:
            if (case.id, arm) in done or (no_llm and arm != "single"):
                continue
            worst = 6 if arm == "agents" else 1
            if ledger.data["attempts"] + worst > budget or campaign.today() + worst > daily_cap:
                print(f"STOP: run {ledger.data['attempts']}/{budget}, today {campaign.today()}")
                return 0
            tel = PagedTelemetry(case, older)
            single = LLMSingleCall(
                build_chat_model(settings), FixtureTelemetry(case), topo, invoker=invoker
            )
            before, bad = invoker.attempts, invoker.failed_attempts
            waited = [0.0]
            token = LLM_RATE_WAIT.set(waited)
            start, error = time.perf_counter(), None
            diag: Diagnosis | None = None
            try:
                if arm == "single":
                    diag = await single.investigate(_incident(case))
                elif arm == "agents":
                    diag = await build_architecture(
                        "v4e", telemetry=tel, topology=topo, shared_invoker=invoker
                    ).investigate(_incident(case))
                else:
                    first = _hyp(done[(case.id, "single")])
                    extra = older if arm == "retry_older" else {}
                    diag = await _retry(single, first, a, topo, extra)
            except Exception as exc:
                error = type(exc).__name__
            wall = time.perf_counter() - start
            LLM_RATE_WAIT.reset(token)
            used = invoker.attempts - before
            ledger.add(used, invoker.failed_attempts - bad)
            campaign.add("ablation_run1", used, invoker.failed_attempts - bad)
            if diag is None:
                failures += 1
                with (OUT / "failures.jsonl").open("a") as fh:
                    fh.write(json.dumps({"case": case.id, "arm": arm, "error": error}) + "\n")
                print(f"  ! {case.id} {arm} {error}", flush=True)
                if failures >= 5:
                    return 0
                break  # the retries need the first answer
            top = diag.top_hypothesis
            row = {
                "case": case.id,
                "arm": arm,
                "service": top.service if top else None,
                "fault": top.fault_type if top else None,
                "confidence": top.confidence if top else 0.0,
                "calls": diag.llm_calls,
                "tokens": diag.tokens,
                "cost_usd": diag.cost_usd,
                "wall_s": round(wall, 2),
                "rate_wait_s": round(waited[0], 2),
                "reason": diag.abstention_reason,
                "notes": diag.validation_notes,
                "recollected": any(e.source.startswith("recollect:") for e in diag.evidence),
                "rationale": top.rationale if top else "",
            }
            with (OUT / "answers.jsonl").open("a") as fh:
                fh.write(json.dumps(row) + "\n")
            done[(case.id, arm)] = row
            print(f"  {case.id} {arm} {row['service']}/{row['fault']} calls={used}", flush=True)
    print(f"run {'complete' if not failures else 'has gaps'}: {ledger.data['attempts']}/{budget}")
    return 0


def mcnemar(a: list[bool], b: list[bool]) -> dict[str, Any]:
    """Exact McNemar, and a Wald 95% interval for the paired difference in points."""
    g = sum(x and not y for x, y in zip(a, b, strict=True))
    s = sum(y and not x for x, y in zip(a, b, strict=True))
    n, d = len(a), g + s
    p = min(1.0, 2 * sum(comb(d, k) for k in range(min(g, s) + 1)) / 2**d) if d else 1.0
    diff = (g - s) / n
    half = 1.96 * ((d - (g - s) ** 2 / n) ** 0.5) / n
    ci = [round(100 * (diff - half), 1), round(100 * (diff + half), 1)]
    return {"only_a": g, "only_b": s, "p": round(p, 5), "diff_points_ci95": ci}


def score(case: DevOpsCase, h: Hypothesis | None) -> dict[str, bool]:
    truth = {(r.service, r.fault_type) for r in case.all_expected_root_causes()}
    if case.expected_healthy:
        return {"correct": h is None, "service": h is None, "false_positive": h is not None}
    return {
        "correct": h is not None and (h.service, h.fault_type) in truth,
        "service": h is not None and h.service in {s for s, _ in truth},
        "false_positive": False,
    }


async def report() -> dict[str, Any]:
    done, topo = _load(OUT), ten_service_topology()
    policies = ("1_rules", "2_single", "3_route", "4_check", "5_agents", "6_retry")
    got: dict[str, list[dict[str, Any]]] = {p: [] for p in (*policies, *ARMS)}
    for case, _ in build_cases():
        decision, a, probe = await route(case, topo)
        rows = {arm: done.get((case.id, arm)) for arm in ARMS}
        no_llm = decision.tier in (TIER_HEALTHY, TIER_PROBE, TIER_NO_DATA)
        if rows["single"] is None or (not no_llm and None in rows.values()):
            continue
        checked = {
            arm: h if supported_by_evidence(h := _hyp(rows[arm]), a) else None
            for arm in ("single", "retry_same", "retry_older")
        } | {"agents": _hyp(rows["agents"])}  # V4e applies its own check
        free = probe if decision.tier == TIER_PROBE else None
        first, accepted = _hyp(rows["single"]), checked["single"]
        fallback = probe if decision.probe_confirmed else None
        escalate = not no_llm and accepted is None and not decision.probe_confirmed
        answer: dict[str, tuple[Hypothesis | None, list[str]]] = {
            "1_rules": (probe, []),
            "2_single": (first, ["single"]),
            "3_route": (free, []) if no_llm else (first, ["single"]),
            "4_check": (free, []) if no_llm else (accepted or fallback, ["single"]),
        }
        for name, arm in (("5_agents", "agents"), ("6_retry", "retry_older")):
            answer[name] = (checked[arm], ["single", arm]) if escalate else answer["4_check"]
        if not no_llm:
            answer |= {arm: (checked[arm], [arm]) for arm in ARMS}
        for name, (h, used) in answer.items():
            costs = {
                k: sum((rows[u] or {}).get(k, 0) for u in used)
                for k in ("calls", "tokens", "cost_usd", "wall_s", "rate_wait_s")
            }
            got[name].append(
                {"case": case.id, "family": case.incident_class, "escalated": escalate}
                | score(case, h)
                | costs
                | {"answer": f"{h.service}/{h.fault_type}" if h else None}
            )

    def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        sick = [r for r in rows if r["family"] != "healthy"]
        named = [r for r in sick if r["service"]]
        n = max(1, len(rows))
        return {
            "cases": len(rows),
            "correct": sum(r["correct"] for r in rows),
            "service_right": f"{len(named)}/{len(sick)}",
            "fault_right_when_service_right": f"{sum(r['correct'] for r in named)}/{len(named)}",
            "false_positives": sum(r["false_positive"] for r in rows),
            "by_family": {
                f: f"{sum(r['correct'] for r in rows if r['family'] == f)}"
                f"/{sum(r['family'] == f for r in rows)}"
                for f in FAMILIES
            },
            "calls_per_case": round(sum(r["calls"] for r in rows) / n, 2),
            "tokens_per_case": round(sum(r["tokens"] for r in rows) / n),
            "usd_per_case": round(sum(r["cost_usd"] for r in rows) / n, 6),
            "seconds_per_case": round(sum(r["wall_s"] - r["rate_wait_s"] for r in rows) / n, 2),
            "escalated": sum(r["escalated"] for r in rows),
        }

    def versus(a: str, b: str) -> dict[str, Any]:
        return mcnemar([r["correct"] for r in got[a]], [r["correct"] for r in got[b]])

    return {
        "configurations": {p: summary(got[p]) for p in policies},
        "head_to_head_on_llm_cases": {arm: summary(got[arm]) for arm in ARMS},
        "tests": {
            f"{a} vs {b}": versus(a, b)
            for a, b in (
                ("agents", "retry_older"),
                ("agents", "retry_same"),
                ("agents", "single"),
                ("retry_older", "retry_same"),
                ("retry_older", "single"),
                ("2_single", "1_rules"),
                ("3_route", "2_single"),
                ("4_check", "3_route"),
                ("5_agents", "4_check"),
                ("6_retry", "4_check"),
                ("5_agents", "6_retry"),
            )
        },
        "critic_collected_more": sum(
            bool((done.get((c.id, "agents")) or {}).get("recollected")) for c, _ in build_cases()
        ),
        "answers": got,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    p.add_argument("--run", action="store_true")
    p.add_argument("--report", action="store_true")
    p.add_argument("--budget", type=int, default=430)
    p.add_argument("--daily-cap", type=int, default=480)
    a = p.parse_args()
    if a.run:
        return asyncio.run(run(a.budget, a.daily_cap))
    if a.report:
        r = asyncio.run(report())
        (OUT / "report.json").write_text(json.dumps(r, indent=1) + "\n")
        print(json.dumps({k: v for k, v in r.items() if k != "answers"}, indent=1))
        return 0
    path = DATA / "cases.jsonl"
    if a.check:
        ok = path.exists() and path.read_text() == render()
        print("OK: complex cases reproduce" if ok else "STALE: complex cases")
        return 0 if ok else 1
    path.write_text(render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
