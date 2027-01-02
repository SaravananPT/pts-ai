"""100 NEW hard cases: does the router keep the AI's advantage after the January fix?

On the first 100 (``hard_cases``) one LLM call scored 87, the router 69 and the rules 64,
because the router accepted "slow" from metrics without reading logs the rules do not
know. The router was then changed: one LLM call when the logs are unfamiliar, and one
supported LLM answer is trusted before the agent team. That change was designed on the
first 100 cases, so it has to be judged on failures it has never seen: these.

Fixed and committed before any LLM saw them:

* Same five groups and sizes as the first suite; 20 new failures, new misleading and
  new alarming lines.
* Main question: final router (``router_e``) vs log rules (``v1_log_rules``), number
  correct by the normal scorer on the first attempt, exact McNemar test, two-sided, 5%.
* Second question: router vs one plain LLM call (``llm_single``), same test.
* A failed provider call counts as wrong on the first attempt; a retry is reported apart.
* ``regex-backtracking`` and ``hash-rounds`` resemble failures in the 150-case suite, on
  which the router was also checked, so the result is given with and without them.
* Published whoever wins. Nothing is tuned on these cases.

Limits: synthetic, three services, and the same author wrote the router and the cases.
It over-represents what rules are bad at, so a win means "better on hard cases".

    python -m opspilot_ai.evaluation.hard_cases_v2 [--check]
"""

from __future__ import annotations

from pathlib import Path

from opspilot_ai.evaluation import hard_cases
from opspilot_ai.evaluation.devops_catalog import DevOpsCase
from opspilot_ai.evaluation.heldout_v2 import ROOT, run_cli
from opspilot_ai.tools.topology import default_topology

DATA_PATH: Path = ROOT / "evaluation_data" / "hard_cases_v2" / "cases.jsonl"
REPORT_PATH: Path = ROOT / "benchmarks" / "hard_cases_v2_deterministic.json"

_LOGS: hard_cases.LogCatalog = {
    "latency": {
        "stale-planner-stats": (
            "planner chose sequential scan on 80M rows; index ignored",
            "statistics last refreshed 41 days ago",
            "statement took 2290 ms, usually 6 ms",
        ),
        "cross-region-route": (
            "upstream endpoint resolved to eu-west, caller is in ap-south",
            "round trip 310 ms, seven trips per request",
            "regional endpoint removed from service list at 09:12",
        ),
        "single-consumer-lag": (
            "consumer group has 1 active member, expected 12",
            "oldest unread message is 94 s old",
            "partition rebalance repeated 14 times",
        ),
        "fsync-stall": (
            "commit waited 1900 ms for journal flush",
            "shared disk busy with snapshot copy",
            "writes serialised behind backup job",
        ),
    },
    "error": {
        "currency-table-empty": (
            "no conversion rate found for INR to USD",
            "rates table has 0 rows after nightly import",
            "quote refused: price could not be computed",
        ),
        "signing-key-rotated": (
            "signature did not verify with key id 2026-11",
            "key id 2027-01 not present in local key set",
            "token refused for every caller since midnight",
        ),
        "enum-unknown-value": (
            "unrecognised payment method UPI_LITE",
            "message rejected by decoder, field method",
            "mobile app 8.4 released this morning",
        ),
        "tenant-column-missing": (
            "column tenant_id of relation orders is not there",
            "migration 0142 marked done but was skipped",
            "all order writes refused by database",
        ),
    },
    "cpu": {
        "regex-backtracking": (
            "pattern match on address field ran 1.9 s",
            "matcher took 40 million steps for a 60 character input",
            "one thread pinned per request, run queue 22",
        ),
        "hash-rounds": (
            "password hash cost changed from 10 to 15",
            "hashing takes 1750 ms of pure compute",
            "all 4 vCPUs at 100 percent",
        ),
        "busy-wait-loop": (
            "poller spins without sleep while queue is empty",
            "user time 398% across 4 cores",
            "involuntary context switches 52k per second",
        ),
        "image-resize-inline": (
            "thumbnail rendering moved into request path",
            "profiler: resize_bicubic is 91% of on-core time",
            "runnable threads 64, cores 4",
        ),
    },
    "memory": {
        "listener-leak": (
            "event listeners registered: 1.3M, one added per request",
            "resident size climbs 12 MB each minute and never drops",
            "full collection frees 1%, pause 1.6 s",
        ),
        "unbounded-cache": (
            "local cache holds 9.4M entries, no eviction policy set",
            "3.9 GB of 4 GB in use",
            "allocator retries before each request is served",
        ),
        "upload-buffered-whole": (
            "upload of 1.8 GB read fully before validation",
            "six uploads held at once, RAM nearly gone",
            "kernel reclaiming pages continuously",
        ),
        "fragmented-arena": (
            "arena has 2.7 GB reserved, 0.4 GB live objects",
            "large allocation retried 30 times to find a free block",
            "footprint doubled since Monday with flat traffic",
        ),
    },
    "crash": {
        "missing-shared-library": (
            "libssl.so.3: cannot open shared object file",
            "process ended before listening on its port",
            "base image updated last night",
        ),
        "port-already-taken": (
            "bind failed: address already in use",
            "startup aborted, exit status 98",
            "previous process still holds port 8080",
        ),
        "stack-exhausted": (
            "recursion depth 11873 while parsing category tree",
            "segmentation fault, core written",
            "supervisor gave up after 5 starts",
        ),
        "secret-mount-absent": (
            "volume db-credentials could not be mounted",
            "container waiting since 06:40, never started",
            "secret was removed by cleanup script",
        ),
    },
}
_MISLEADING = (
    "last month: heap dump taken during load drill, issue closed",
    "wiki: 'too many requests' normally clears in a minute",
    "sandbox account only: invalid credentials for test user",
    "postmortem link: queue depth alarm of 12 December, fixed",
    "dev cluster notice: no space left on build agent 3",
)
_SCARY_BUT_FINE = (
    "failover rehearsal passed; primary switched and switched back",
    "feature rejected by gate for beta users; default path used",
    "old certificate removed after the new one was live for a week",
    "batch worker killed after finishing its last job (planned)",
    "3 of 9 replicas drained for kernel patch, capacity is enough",
)


def build_cases() -> list[DevOpsCase]:
    return hard_cases.build_cases(
        _LOGS, _MISLEADING, _SCARY_BUT_FINE, id_prefix="p18-hard", seed="hard-cases-v2"
    )


def main() -> int:
    return run_cli("hard_cases_v2", DATA_PATH, REPORT_PATH, build_cases(), default_topology())


if __name__ == "__main__":
    raise SystemExit(main())
