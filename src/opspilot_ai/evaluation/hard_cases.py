"""100 hard cases: does an LLM beat simple rules where rules should struggle? (January 2027)

On the 150-case suite the final version and the free rules were too close to call, and
108 cases needed no LLM at all. This suite is deliberately NOT a fair sample of normal
incidents. It over-represents what rules are bad at: unfamiliar failures, several
failures at once, missing data and misleading logs. A win here means "better on hard
cases", never "better overall".

Fixed before anything was run on it:

* Main question: final router (``router_e``) vs log rules (``v1_log_rules``), number
  correct by the normal scorer, exact McNemar test, two-sided, 5% level.
* Second question: one plain LLM call (``llm_single``) vs the same rules. The router
  calls an LLM only when the rules look unsure, so it can hide what an LLM could do.
* A failed provider call counts as wrong on the first attempt; a retry is reported apart.
* The result is published whoever wins. Nothing is tuned on these cases.

The log lines describe realistic failures in plain engineering words. They were not
checked against ``tools/signatures.py`` before the cases were committed. Every incident
can be solved from its telemetry. Limits: synthetic, three services, one author.

    python -m opspilot_ai.evaluation.hard_cases [--check]
"""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path

from opspilot_ai.evaluation.devops_catalog import DevOpsCase, ServiceSignal
from opspilot_ai.evaluation.failure_model import (
    CHAIN,
    FailureMechanism,
    emit_signals,
    healthy_signals,
)
from opspilot_ai.evaluation.heldout_v2 import _REVIEW, _SYMPTOM, ROOT, run_cli
from opspilot_ai.evaluation.scenarios import RootCause
from opspilot_ai.tools.topology import default_topology

DATA_PATH: Path = ROOT / "evaluation_data" / "hard_cases" / "cases.jsonl"
REPORT_PATH: Path = ROOT / "benchmarks" / "hard_cases_deterministic.json"

# fault -> failure name -> log lines. Four unfamiliar failures per fault type.
LogCatalog = dict[str, dict[str, tuple[str, str, str]]]
_LOGS: LogCatalog = {
    "latency": {
        "vacuum-blocked-table": (
            "waiting 2.4 s for AccessExclusiveLock held by maintenance job",
            "41 sessions queued behind pid 8812",
            "table rewrite of ledger_entries still running",
        ),
        "dns-search-path": (
            "each lookup tries 5 search domains before success",
            "name lookup took 1980 ms, answer correct",
            "resolver ndots setting changed in last deploy",
        ),
        "n-plus-one": (
            "request issued 412 separate SELECT statements",
            "database round trips per request: 412, was 3",
            "lazy loading enabled for order items",
        ),
        "cold-storage-tier": (
            "volume burst balance 0%; reads limited to 100 per second",
            "read wait 2100 ms on data volume",
            "disk queue length 61",
        ),
    },
    "error": {
        "bad-feature-flag": (
            "flag new_tax_engine on for 100% of users",
            "TaxEngineV2 returned no result; request aborted",
            "rollout started 4 minutes before first failure",
        ),
        "contract-change": (
            "response field amount is now a string, expected a number",
            "cannot convert '12.50 EUR' to decimal",
            "partner API moved to version 9 today",
        ),
        "id-overflow": (
            "value 2147483648 is out of range for column id",
            "insert rejected: sequence reached its maximum",
            "every new row fails, reads still work",
        ),
        "readonly-failover": (
            "cannot execute INSERT in a read-only transaction",
            "connected to replica after failover; writes refused",
            "primary role moved to zone b",
        ),
    },
    "cpu": {
        "runaway-json": (
            "serializer busy 1.8 s per request on nested payload",
            "4 of 4 cores at 99%",
            "sampling profile: 88% of samples in toJson()",
        ),
        "crypto-miner": (
            "unknown process kworkerds using 380% of processor",
            "load 31 on a 4-core node",
            "outbound connections to mining pool port 3333",
        ),
        "compression-level": (
            "gzip level raised from 1 to 9 in last release",
            "compute time per response up from 12 ms to 1700 ms",
            "all worker threads runnable, none waiting on io",
        ),
        "log-debug-storm": (
            "debug logging formats 90k lines per second",
            "processor time mostly in string formatting",
            "cores fully busy; no disk or network wait",
        ),
    },
    "memory": {
        "session-hoarding": (
            "2.1M sessions kept in process, none released since start",
            "RSS grew from 600 MB to 3.8 GB in 5 hours; limit 4 GB",
            "collector pauses 1.4 s, frees almost nothing",
        ),
        "swap-thrash": (
            "swap in use 97%; pages moved in and out constantly",
            "major page faults 9200 per second",
            "working set larger than RAM given to the pod",
        ),
        "offheap-buffers": (
            "direct buffer pool 2.9 GB, never returned",
            "native allocations up 40 MB per minute",
            "process footprint at 98% of its quota",
        ),
        "giant-query-result": (
            "loaded 6.2M rows into a list before paging",
            "garbage collector running 71% of the time",
            "free RAM 40 MB of 4 GB",
        ),
    },
    "crash": {
        "license-expired": (
            "licence check failed at boot; shutting down",
            "service exits 3 s after every start",
            "restart count 27",
        ),
        "bad-image-arch": (
            "exec format error",
            "image built for arm64, node is amd64",
            "container never reached running state",
        ),
        "node-lost": (
            "node ip-10-0-4-17 stopped reporting to the control plane",
            "pod stuck in Terminating",
            "no replacement scheduled: volume still attached",
        ),
        "assertion-abort": (
            "assertion failed: offset <= size; aborting",
            "process terminated with signal 6",
            "same input kills every new instance",
        ),
    },
}
# fault -> how callers see it, can it answer, error rate, seconds per request
_SHAPE: dict[str, tuple[str, bool, float, float]] = {
    "latency": ("timeout", True, 0.04, 2.4),
    "error": ("5xx", True, 0.75, 0.09),
    "cpu": ("timeout", True, 0.02, 2.2),
    "memory": ("timeout", True, 0.06, 2.3),
    "crash": ("conn_error", False, 0.0, 0.05),
}
# Old or unrelated trouble that is not the cause.
_MISLEADING = (
    "yesterday 03:10: out of memory in nightly report job, resolved",
    "runbook example: 'connection refused' means the service is down",
    "staging only: certificate has expired",
    "load test last week reached cpu throttling at 9k rps",
    "ticket 5521 closed: slow query fixed by new index",
)
_SCARY_BUT_FINE = (
    "chaos drill finished; instance killed and replaced as planned",
    "canary failed checks and was rolled back before taking traffic",
    "fallback used for recommendations; customers not affected",
    "autoscaler removed 2 idle instances (exit by request)",
    "blocked 340 login attempts from one address",
)


def _add_logs(signals: dict[str, ServiceSignal], service: str, *lines: str) -> None:
    s = signals[service]
    signals[service] = s.model_copy(update={"logs": [*s.logs, *lines]})


def build_cases(
    logs: LogCatalog = _LOGS,
    misleading: tuple[str, ...] = _MISLEADING,
    scary_but_fine: tuple[str, ...] = _SCARY_BUT_FINE,
    id_prefix: str = "p17-hard",
    seed: str = "hard-cases",
) -> list[DevOpsCase]:
    """The defaults are the first 100 cases; ``hard_cases_v2`` passes new failures."""

    def _mech(fault: str, name: str) -> FailureMechanism:
        outcome, reachable, errors, latency = _SHAPE[fault]
        return FailureMechanism(
            name, fault, "hard", True, outcome, reachable, errors, latency, logs[fault][name]
        )

    def _rng(key: str) -> random.Random:
        return random.Random(f"{seed}:{key}")

    cases: list[DevOpsCase] = []

    def add(
        family: str,
        signals: dict[str, ServiceSignal],
        *causes: tuple[FailureMechanism, str],
    ) -> None:
        roots = [RootCause(service=s, fault_type=m.symptom) for m, s in causes]
        cases.append(
            DevOpsCase(
                id=f"{id_prefix}-{len(cases) + 1:03d}",
                category="hard-cases",
                incident_class=family,
                symptom=_SYMPTOM if causes else _REVIEW,
                signals=signals,
                expected_root_cause=(
                    roots[0] if roots else RootCause(service="none", fault_type="none")
                ),
                expected_root_causes_secondary=roots[1:],
                mechanism="+".join(m.mechanism for m, _ in causes),
                known=False,
                expected_healthy=not causes,
                investigation="iterative",
            )
        )

    flat = [(fault, name) for fault, group in logs.items() for name in group]

    # 1. Unfamiliar failures (40): each of the 20, on two of the three services.
    for i, (fault, name) in enumerate(flat):
        for k in (0, 1):
            root = CHAIN[(i + k) % 3]
            mech = _mech(fault, name)
            add(
                "unfamiliar",
                emit_signals(mech, root, "elevated", _rng(f"u:{name}:{k}")),
                (mech, root),
            )

    # 2. Unfamiliar failure plus old or unrelated trouble in another service's log (15).
    for i, (fault, name) in enumerate(flat[::4] + flat[1::4] + flat[2::4]):
        root, other = CHAIN[i % 3], CHAIN[(i + 1 + i // 3 % 2) % 3]
        mech = _mech(fault, name)
        signals = emit_signals(mech, root, "elevated", _rng(f"m:{name}"))
        _add_logs(signals, other, misleading[i % 5])
        add("misleading-logs", signals, (mech, root))

    # 3. Missing data (15): the failing service sends no logs (latency and error only, which
    #    metrics still show), or the middle service is dark and only the ends are visible.
    for i, (fault, name) in enumerate(flat[:8]):
        mech = _mech(fault, name)
        root = CHAIN[i % 3]
        gap = replace(mech, telemetry_gap="root_logs")
        add("missing-data", emit_signals(gap, root, "elevated", _rng(f"g:{name}")), (mech, root))
    for fault, name in flat[2:16:2]:
        mech = _mech(fault, name)
        gap = replace(mech, telemetry_gap="mid_all")
        signals = emit_signals(gap, "payment-service", "elevated", _rng(f"d:{name}"))
        add("missing-data", signals, (mech, "payment-service"))

    # 4. Two unfamiliar failures at once (15). The deeper one is the expected answer, as in
    #    the earlier suites; naming the other one is reported separately.
    spots = (
        ("payment-service", "order-service"),
        ("payment-service", "api-gateway"),
        ("order-service", "api-gateway"),
    )
    answering = [f for f in flat if f[0] != "crash"]
    for i in range(15):
        a, b = answering[i], answering[(i + 5) % len(answering)]
        deep, shallow = spots[i % 3]
        m1, m2 = _mech(*a), _mech(*b)
        rng = _rng(f"two:{i}")
        signals = emit_signals(m1, deep, "severe", rng)
        second = emit_signals(m2, shallow, "severe", rng)[shallow]
        signals[shallow] = second.model_copy(
            update={"dependency_failures": signals[shallow].dependency_failures}
        )
        add("two-failures", signals, (m1, deep), (m2, shallow))

    # 5. Healthy systems with alarming log lines (15).
    for i in range(15):
        signals = healthy_signals(_rng(f"h:{i}"))
        _add_logs(signals, CHAIN[i % 3], scary_but_fine[i % 5], misleading[(i + i // 5) % 5])
        add("healthy-alarming", signals)
    return cases


def main() -> int:
    return run_cli("hard_cases", DATA_PATH, REPORT_PATH, build_cases(), default_topology())


if __name__ == "__main__":
    raise SystemExit(main())
