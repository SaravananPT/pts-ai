# 10. Idempotency and crash safety. Status: implemented; **at-most-once** dispatch, not exactly-once

**Problem.** Networks drop responses and clients retry. Processes crash. A
remediation must never run twice because a client retried, and a crash must
never leave the operator guessing silently.

## What is guaranteed (and what isn't)

| Property | Guarantee | Demonstrated by |
|---|---|---|
| Duplicate **proposal** (same `Idempotency-Key`) | One proposal, no second diagnosis (no LLM re-billing) | `test_idempotent_proposal`, `test_concurrent_same_key_creates_one_proposal` |
| Key reused for another incident | 422 | the same tests |
| Duplicate **approval** (same approver and decision) | No-op; a conflicting decision gets 409 | `test_duplicate_approval_is_idempotent_but_conflicting_one_is_refused` |
| **Concurrent execute** (10 threads) | Exactly 1 executor call, 9 conflicts | `test_concurrent_execute_runs_exactly_once` |
| **Lost response**, then a retried execute | The stored outcome is returned (`replayed=true`), never re-run | `examples.json` (`executor_calls: 1`) |
| Crash **before** dispatch | Recovery → `failed` ("never ran") | `test_crash_before_dispatch_recovers_to_failed_never_ran` |
| Crash **after** dispatch, before the result | Recovery → `outcome_unknown`; **never re-executed automatically** | `test_crash_after_dispatch_is_outcome_unknown_and_never_rerun` |
| State across restart | Persisted | `test_state_survives_restart` |
| **Exactly-once effect** | **Not claimed.** A crash between the side effect and recording it makes the outcome unknown; a human resolves it. | n/a |

## Source and internal working

`remediation/workflow.py`:

1. `propose`: the `idempotency_key` column is UNIQUE. A concurrent insert that
   loses gets an IntegrityError and returns the winner's row.
2. `decide`: `UPDATE … WHERE state='proposed'`. If rowcount ≠ 1, it changed
   concurrently.
3. `execute`:
   - `UPDATE … SET state='executing', executing_since=? WHERE state='approved'`:
     only one caller gets rowcount 1;
   - then a **durable intent marker**, `dispatched_at` plus an audit event,
     committed **before** the executor runs;
   - then the side effect;
   - then `_finish`.
4. `recover_interrupted()` (run at API start-up): rows in `executing` past the
   5-minute lease → `failed` if `dispatched_at IS NULL`, else `outcome_unknown`.
   Each transition is itself compare-and-set, so it's safe to run concurrently.

**Simulated crash in the tests:** `_ProcessKilledError(BaseException)` raised
from the executor. It is not caught by the `except Exception` handler, which
models a process dying mid-call.

## Configuration

| Setting | Value | Class |
|---|---|---|
| `EXECUTION_LEASE` | 5 min | Operational configuration |
| `Idempotency-Key` header | ≤128 chars, client-chosen | Inference/API configuration (contract) |
| SQLite WAL + busy timeout | on | Operational configuration |

## Design decisions and alternatives

- **At-most-once** with an explicit `outcome_unknown` state, instead of retrying
  automatically. A blind restart retry could restart a service twice. The honest
  answer to "did it run?" is sometimes "unknown; check".
- **Exactly-once would need** an idempotent executor (the target dedupes by
  action id) or a transactional outbox to an executor that acknowledges ids.
  **Proposed**; the simulated executor has no such API.
- **The lease** stops a slow but live execution from being "recovered" while it
  is still running.

## Edge cases

- An approval expires between approve and execute → `expired` (409).
- Pre-check finds the target already healthy → `failed`
  `{"aborted": "pre-check: <svc> no longer impaired (error_rate=…, latency=…)"}`,
  and the executor is never called.
- An old DB without the new columns → migrated in place (tested).

## Interview Q&A

- **Is this exactly-once?** No. Dispatch is at-most-once, and duplicate requests
  are idempotent. A crash between the effect and the record yields
  `outcome_unknown`, surfaced to a human. Exactly-once needs the executor's
  cooperation.
- **Why commit `dispatched_at` before calling the executor?** It's the only way
  for recovery to distinguish "never ran" (safe to mark failed) from "may have
  run" (must not retry).
