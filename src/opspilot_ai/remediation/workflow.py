"""Durable, idempotent remediation workflow (Phase 15): propose, approve, execute, verify.

The CLI pipeline (``pipeline.py``) runs the whole loop in one process with an
in-memory approval. An HTTP workflow needs state that survives restarts and
concurrent requests, so every step here is a **compare-and-set state
transition** in SQLite (already a project dependency):

    proposed ──approve──▶ approved ──execute──▶ executing ──▶ executed | failed
        │                    │                     │ (crash, lease expired)
        ├──reject──▶ rejected │                     ├─ not dispatched ─▶ failed
        └──(TTL)───▶ expired ◀┘ (approval TTL)      └─ dispatched ─────▶ outcome_unknown

Guarantees, each covered by a test:

* **Idempotent proposals:** the same ``Idempotency-Key`` returns the same
  proposal (UNIQUE constraint), never a second one.
* **Single execution:** ``approved → executing`` is one ``UPDATE ... WHERE
  state='approved'``. Under concurrent execute requests exactly one wins; the
  others see a conflict. Durable, so a restart cannot re-run it.
* **No restart storms:** one execution at a time across the system, a cooldown per
  service, and an hourly limit per service. If restarting did not help twice, a
  person has to find out why.
* **Separation of duties:** the approver identity must differ from the proposer's.
* **Expiry:** proposals and approvals expire. Acting on an expired one fails, and
  the approval is checked again in the same statement that records the dispatch.
* **Binding:** execution runs only the stored action (its ``action_id``), never
  parameters supplied at execute time.
* **Pre-execution check:** the target is re-checked just before execution. If
  it is no longer impaired, execution is aborted (``failed``, reason recorded)
  instead of restarting a healthy service.
* **Post-execution verification:** system-level (``VerificationResult.outcome``);
  partial recovery is recorded as such.
* **Audit:** every transition and its audit record commit in ONE transaction, so
  neither can exist without the other.
* **Crash recovery (at-most-once, NOT exactly-once):** ``dispatched_at`` is
  committed immediately BEFORE the executor is called. A row left in
  ``executing`` past ``EXECUTION_LEASE`` is recovered by ``recover_interrupted``:
  not dispatched means provably never ran (``failed``); dispatched without a
  recorded result means the action MAY have run (``outcome_unknown``). That
  state needs a human to check the system, and it is never auto re-executed.
  Exactly-once would need an idempotent executor that can be queried by
  action id; the simulated executor is not, so it is not claimed.
* **Lost responses:** ``execute`` on a finished proposal returns the stored
  outcome (``replayed=True``) and never runs the action again; ``decide``
  repeated by the same approver with the same decision is a no-op.

The LLM never reaches this module: the action comes from the deterministic
planner, and only allowlisted actions on simulated services are executed.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from opspilot_ai.remediation.executor import ExecutionTimeoutError
from opspilot_ai.schemas.remediation import RemediationAction, VerificationResult

PROPOSAL_TTL = timedelta(minutes=15)
APPROVAL_TTL = timedelta(minutes=10)
# A healthy execution finishes well within this (restart + verification);
# only rows stuck longer are treated as interrupted by a crash.
EXECUTION_LEASE = timedelta(minutes=5)
# Same-service limits. A refused request stays approved and can be retried later.
RESTART_COOLDOWN = timedelta(minutes=10)
MAX_RESTARTS_PER_HOUR = 2
_MIGRATIONS = {"executing_since": "TEXT", "dispatched_at": "TEXT"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id     TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    incident_id     TEXT NOT NULL,
    action_json     TEXT NOT NULL,
    action_id       TEXT NOT NULL,
    diagnosis_json  TEXT NOT NULL,
    state           TEXT NOT NULL,
    proposed_by     TEXT NOT NULL,
    approved_by     TEXT,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    approval_expires_at TEXT,
    result_json     TEXT
);
CREATE TABLE IF NOT EXISTS remediation_audit (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id TEXT NOT NULL,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event       TEXT NOT NULL,
    detail      TEXT NOT NULL
);
"""


class WorkflowError(Exception):
    """A refused transition. ``status`` is the HTTP status to return."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class Executor(Protocol):
    def execute(self, action: RemediationAction) -> str: ...


class Verifier(Protocol):
    async def capture_baseline(self, service: str) -> Any: ...
    async def capture_baselines(self, services: list[str]) -> dict[str, Any]: ...
    async def verify(
        self, service: str, *, baseline: Any = None, watch: dict[str, Any] | None = None
    ) -> VerificationResult: ...


class PreCheck(Protocol):
    async def __call__(self, action: RemediationAction) -> tuple[bool, str]: ...


@dataclass
class Proposal:
    proposal_id: str
    incident_id: str
    action: RemediationAction
    state: str
    proposed_by: str
    approved_by: str | None
    created_at: datetime
    expires_at: datetime
    approval_expires_at: datetime | None
    diagnosis: dict[str, Any]
    result: dict[str, Any] | None
    replayed: bool = False  # True when execute() returned a stored outcome

    def public(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "incident_id": self.incident_id,
            "action": self.action.model_dump(),
            "state": self.state,
            "proposed_by": self.proposed_by,
            "approved_by": self.approved_by,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "approval_expires_at": (
                self.approval_expires_at.isoformat() if self.approval_expires_at else None
            ),
            "result": self.result,
            "replayed": self.replayed,
        }


def _now() -> datetime:
    return datetime.now(UTC)


class RemediationWorkflow:
    def __init__(
        self,
        db_path: Path | str,
        *,
        executor: Executor,
        verifier: Verifier,
        watch_services: list[str],
        pre_check: PreCheck | None = None,
        clock: Any = _now,
    ) -> None:
        self._path = str(db_path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._executor = executor
        self._verifier = verifier
        self._watch = list(watch_services)
        self._pre_check = pre_check
        self._clock = clock
        with self._db() as db:
            db.executescript(_SCHEMA)
            cols = {r["name"] for r in db.execute("PRAGMA table_info(proposals)")}
            for col, typ in _MIGRATIONS.items():  # additive, for existing DBs
                if col not in cols:
                    db.execute(f"ALTER TABLE proposals ADD COLUMN {col} {typ}")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        # Autocommit; each statement is atomic. `with sqlite3.connect()` alone
        # would never CLOSE the connection, so close explicitly.
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA journal_mode=WAL")
            yield db
        finally:
            db.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction: a state change and its audit record commit together
        or not at all."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    # --- audit ---------------------------------------------------------------
    def _audit(self, db: sqlite3.Connection, pid: str, actor: str, event: str, detail: str) -> None:
        db.execute(
            "INSERT INTO remediation_audit (proposal_id, at, actor, event, detail) "
            "VALUES (?, ?, ?, ?, ?)",
            (pid, self._clock().isoformat(), actor, event, detail),
        )

    def audit_trail(self, proposal_id: str) -> list[dict[str, str]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT at, actor, event, detail FROM remediation_audit "
                "WHERE proposal_id=? ORDER BY seq",
                (proposal_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- read ----------------------------------------------------------------
    def get(self, proposal_id: str) -> Proposal:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,)
            ).fetchone()
        if row is None:
            raise WorkflowError("proposal not found", status=404)
        return self._expire_if_needed(self._row(row))

    def find_by_key(self, idempotency_key: str) -> Proposal | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM proposals WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        return self._expire_if_needed(self._row(row)) if row is not None else None

    def list_recent(self, limit: int = 50) -> list[Proposal]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM proposals ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [self._expire_if_needed(self._row(r)) for r in rows]

    def _row(self, r: sqlite3.Row) -> Proposal:
        return Proposal(
            proposal_id=r["proposal_id"],
            incident_id=r["incident_id"],
            action=RemediationAction.model_validate_json(r["action_json"]),
            state=r["state"],
            proposed_by=r["proposed_by"],
            approved_by=r["approved_by"],
            created_at=datetime.fromisoformat(r["created_at"]),
            expires_at=datetime.fromisoformat(r["expires_at"]),
            approval_expires_at=(
                datetime.fromisoformat(r["approval_expires_at"])
                if r["approval_expires_at"]
                else None
            ),
            diagnosis=json.loads(r["diagnosis_json"]),
            result=json.loads(r["result_json"]) if r["result_json"] else None,
        )

    def _expire_if_needed(self, p: Proposal) -> Proposal:
        now = self._clock()
        expired = (p.state == "proposed" and now >= p.expires_at) or (
            p.state == "approved"
            and p.approval_expires_at is not None
            and now >= p.approval_expires_at
        )
        if not expired:
            return p
        with self._tx() as db:
            cur = db.execute(
                "UPDATE proposals SET state='expired' WHERE proposal_id=? AND state=?",
                (p.proposal_id, p.state),
            )
            if cur.rowcount:
                self._audit(db, p.proposal_id, "system", "expired", f"from {p.state}")
        p.state = "expired"
        return p

    # --- transitions ---------------------------------------------------------
    def propose(
        self,
        *,
        incident_id: str,
        action: RemediationAction,
        diagnosis: dict[str, Any],
        proposed_by: str,
        idempotency_key: str | None,
    ) -> tuple[Proposal, bool]:
        """Returns (proposal, created). An existing key returns the original proposal."""
        idempotency_key = idempotency_key or None  # an empty key is no key
        if idempotency_key:
            with self._db() as db:
                row = db.execute(
                    "SELECT * FROM proposals WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
            if row is not None:
                existing = self._row(row)
                if existing.incident_id != incident_id:
                    raise WorkflowError("idempotency key reused for a different incident", 422)
                return self._expire_if_needed(existing), False
        pid = uuid.uuid4().hex
        now = self._clock()
        try:
            with self._tx() as db:
                db.execute(
                    "INSERT INTO proposals (proposal_id, idempotency_key, incident_id, "
                    "action_json, action_id, diagnosis_json, state, proposed_by, created_at, "
                    "expires_at) VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?)",
                    (
                        pid,
                        idempotency_key,
                        incident_id,
                        action.model_dump_json(),
                        action.action_id,
                        json.dumps(diagnosis, default=str),
                        proposed_by,
                        now.isoformat(),
                        (now + PROPOSAL_TTL).isoformat(),
                    ),
                )
                self._audit(
                    db, pid, proposed_by, "proposed", f"{action.action_type} {action.target}"
                )
        except sqlite3.IntegrityError:
            # A concurrent request with the same key won the insert: return it.
            return self.propose(
                incident_id=incident_id,
                action=action,
                diagnosis=diagnosis,
                proposed_by=proposed_by,
                idempotency_key=idempotency_key,
            )
        return self.get(pid), True

    def decide(self, proposal_id: str, *, approve: bool, approver: str, note: str = "") -> Proposal:
        p = self.get(proposal_id)
        decided = "approved" if approve else "rejected"
        if p.state == decided and p.approved_by == approver:
            return p  # duplicate (e.g. a retried request whose response was lost)
        if p.state != "proposed":
            raise WorkflowError(f"cannot decide a proposal in state '{p.state}'")
        if approver == p.proposed_by:
            raise WorkflowError("separation of duties: proposer cannot approve", status=403)
        new_state = "approved" if approve else "rejected"
        approval_expiry = (self._clock() + APPROVAL_TTL).isoformat() if approve else None
        with self._tx() as db:
            cur = db.execute(
                "UPDATE proposals SET state=?, approved_by=?, approval_expires_at=? "
                "WHERE proposal_id=? AND state='proposed' AND expires_at > ?",
                (new_state, approver, approval_expiry, proposal_id, self._clock().isoformat()),
            )
            if cur.rowcount != 1:
                raise WorkflowError("proposal changed concurrently; re-read and retry")
            self._audit(db, proposal_id, approver, new_state, note or "-")
        return self.get(proposal_id)

    async def execute(self, proposal_id: str, *, actor: str) -> Proposal:
        p = self.get(proposal_id)
        if p.state in ("executed", "failed", "outcome_unknown"):
            # Lost-response retry: return the recorded outcome, never re-run.
            with self._db() as db:
                self._audit(db, proposal_id, actor, "execute_replayed", p.state)
            p.replayed = True
            return p
        if p.state != "approved":
            raise WorkflowError(f"cannot execute a proposal in state '{p.state}'")
        with self._tx() as db:
            # The single-execution guarantee: exactly one caller moves it out of
            # 'approved'. Every other concurrent caller gets rowcount 0.
            self._check_restart_limits(db, p)
            now = self._clock().isoformat()
            cur = db.execute(
                "UPDATE proposals SET state='executing', executing_since=? "
                "WHERE proposal_id=? AND state='approved' AND approval_expires_at > ?",
                (now, proposal_id, now),
            )
            if cur.rowcount != 1:
                raise WorkflowError("already executing, executed or expired; re-read and retry")
            self._audit(db, proposal_id, actor, "executing", p.action.action_id)

        action = p.action  # the STORED, approved action, never caller input
        try:
            if self._pre_check is not None:
                still_needed, why = await self._pre_check(action)
                if not still_needed:
                    return self._finish(proposal_id, actor, "failed", {"aborted": why})
            baseline = await self._verifier.capture_baseline(action.target)
            watch = await self._verifier.capture_baselines(
                [s for s in self._watch if s != action.target]
            )
            if not self._dispatch(proposal_id, actor, action):
                return self._finish(
                    proposal_id,
                    actor,
                    "failed",
                    {"aborted": "approval expired before dispatch; the action never ran"},
                )
            # In a thread: a slow restart must not freeze every other API request.
            output = await asyncio.to_thread(self._executor.execute, action)
        except WorkflowError:
            raise
        except ExecutionTimeoutError as exc:  # it may still have happened
            return self._finish(proposal_id, actor, "outcome_unknown", {"error": str(exc)})
        except Exception as exc:  # recorded and surfaced, never silently retried
            return self._finish(proposal_id, actor, "failed", {"error": type(exc).__name__})
        try:
            verification = await self._verifier.verify(
                action.target, baseline=baseline, watch=watch or None
            )
        except Exception as exc:  # the restart DID run: say so, and claim no recovery
            verification = VerificationResult(
                recovered=False,
                outcome="unverified",
                detail=f"recovery check failed: {type(exc).__name__}. Check the service manually.",
            )
        state = "executed"
        return self._finish(
            proposal_id,
            actor,
            state,
            {"output": output, "verification": verification.model_dump()},
        )

    def _check_restart_limits(self, db: sqlite3.Connection, p: Proposal) -> None:
        """Refuse an execution that overlaps or repeats another. Runs inside the same
        write transaction as the claim, so two requests cannot both pass."""
        now = self._clock()
        busy = db.execute(
            "SELECT json_extract(action_json, '$.target') AS target FROM proposals "
            "WHERE state='executing' AND (executing_since >= ? OR dispatched_at >= ?) "
            "AND proposal_id != ?",
            (*[(now - EXECUTION_LEASE).isoformat()] * 2, p.proposal_id),
        ).fetchone()
        if busy is not None:
            raise WorkflowError(f"another execution is in progress ({busy['target']}); wait for it")
        recent = [
            datetime.fromisoformat(r["dispatched_at"])
            for r in db.execute(
                "SELECT dispatched_at FROM proposals WHERE dispatched_at >= ? "
                "AND json_extract(action_json, '$.target') = ?",
                ((now - timedelta(hours=1)).isoformat(), p.action.target),
            )
        ]
        if len(recent) >= MAX_RESTARTS_PER_HOUR:
            raise WorkflowError(
                f"{p.action.target} was already restarted {len(recent)} times in the last hour; "
                "restarting is not fixing it, investigate manually"
            )
        if recent and now - max(recent) < RESTART_COOLDOWN:
            raise WorkflowError(
                f"{p.action.target} was restarted less than "
                f"{int(RESTART_COOLDOWN.total_seconds() // 60)} minutes ago; let it settle first"
            )

    def _dispatch(self, pid: str, actor: str, action: RemediationAction) -> bool:
        """Durable intent marker, committed BEFORE the side effect, so crash recovery
        can tell "never ran" from "may have run".

        Returns False if the approval has expired. Raises if this worker no longer
        owns the execution (it stalled past the lease and recovery closed it)."""
        now = self._clock().isoformat()
        lease_start = (self._clock() - EXECUTION_LEASE).isoformat()
        with self._tx() as db:
            # The lease is what keeps other executions out. Once it has passed, another
            # one may be running, so this worker must not act any more.
            late = db.execute(
                "UPDATE proposals SET state='failed' WHERE proposal_id=? AND state='executing' "
                "AND dispatched_at IS NULL AND executing_since < ?",
                (pid, lease_start),
            )
            if late.rowcount == 1:
                self._audit(db, pid, actor, "failed", "stalled before dispatch; it never ran")
            cur = db.execute(
                "UPDATE proposals SET dispatched_at=? WHERE proposal_id=? "
                "AND state='executing' AND dispatched_at IS NULL AND approval_expires_at > ?",
                (now, pid, now),
            )
            if cur.rowcount == 1:
                self._audit(db, pid, actor, "dispatched", action.action_id)
                return True
            row = db.execute("SELECT state FROM proposals WHERE proposal_id=?", (pid,)).fetchone()
        if row["state"] != "executing":
            raise WorkflowError(f"execution was closed as '{row['state']}'; the action did not run")
        return False

    def recover_interrupted(self, *, actor: str = "system:recovery") -> dict[str, list[str]]:
        """Resolve executions interrupted by a crash (rows in ``executing`` past
        the lease). Safe to run concurrently and repeatedly: each transition is
        a compare-and-set on ``state='executing'``. Run it at startup."""
        cutoff = (self._clock() - EXECUTION_LEASE).isoformat()
        out: dict[str, list[str]] = {"failed": [], "outcome_unknown": []}
        with self._tx() as db:  # holds the write lock, so no worker can dispatch meanwhile
            rows = db.execute(
                "SELECT proposal_id, dispatched_at FROM proposals "
                "WHERE state='executing' AND (executing_since IS NULL OR executing_since < ?)",
                (cutoff,),
            ).fetchall()
            for r in rows:
                if r["dispatched_at"] is None:
                    state = "failed"
                    detail = {"aborted": "interrupted before dispatch; the action never ran"}
                else:
                    state = "outcome_unknown"
                    detail = {
                        "interrupted": "crashed after dispatch, before the result was recorded; "
                        "the action MAY have run. Check the service, then resolve manually. "
                        "It will not be re-executed automatically."
                    }
                cur = db.execute(
                    "UPDATE proposals SET state=?, result_json=? "
                    "WHERE proposal_id=? AND state='executing'",
                    (state, json.dumps(detail), r["proposal_id"]),
                )
                if cur.rowcount == 1:
                    self._audit(db, r["proposal_id"], actor, state, json.dumps(detail))
                    out[state].append(r["proposal_id"])
        return out

    def _finish(self, pid: str, actor: str, state: str, result: dict[str, Any]) -> Proposal:
        with self._tx() as db:
            cur = db.execute(
                "UPDATE proposals SET state=?, result_json=? WHERE proposal_id=? "
                "AND state='executing'",
                (state, json.dumps(result, default=str), pid),
            )
            # Recovery may have closed the row meanwhile: keep the late result on the
            # audit trail without claiming a transition that did not happen.
            event = state if cur.rowcount == 1 else "late_result"
            self._audit(db, pid, actor, event, json.dumps(result, default=str)[:500])
        return self.get(pid)


def telemetry_pre_check(telemetry: Any) -> PreCheck:
    """Default pre-execution check: is the target still impaired right now?

    Uses the gate's a priori anomaly thresholds. A target that is reachable with
    a normal error rate and latency is no longer impaired, so restarting it would
    be acting on stale information."""
    from opspilot_ai.guardrails.evidence_validation import ANOMALY_ERROR_RATE, ANOMALY_LATENCY_S

    async def check(action: RemediationAction) -> tuple[bool, str]:
        m = await telemetry.fetch_metrics(action.target)
        if not m.reachable:
            return True, "target unreachable"
        if m.error_rate >= ANOMALY_ERROR_RATE or m.avg_latency_s >= ANOMALY_LATENCY_S:
            return True, "target still anomalous"
        return False, (
            f"pre-check: {action.target} no longer impaired "
            f"(error_rate={m.error_rate:.2f}, latency={m.avg_latency_s:.2f}s)"
        )

    return check
