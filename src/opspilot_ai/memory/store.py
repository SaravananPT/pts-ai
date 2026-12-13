"""SQLite-backed incident memory.

Long-term memory of past incidents and their resolutions, so the system can
recognize a recurring problem and recall what worked. SQLite (stdlib, no extra
service) keeps the local footprint tiny; the same interface can later be backed
by Postgres/pgvector for semantic recall (see ADR-0006).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from opspilot_ai.schemas.memory import MemoryRecord
from opspilot_ai.schemas.remediation import ResolutionReport

_DEFAULT_DB = Path("data/local/incidents.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    diagnosed_service TEXT,
    diagnosed_fault TEXT,
    action_type TEXT,
    action_target TEXT,
    resolved INTEGER NOT NULL,
    detail TEXT
);
"""


class IncidentMemory:
    def __init__(self, db_path: Path | str = _DEFAULT_DB) -> None:
        self._path = Path(db_path)
        if self._path.parent != Path():
            self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        return conn

    def record(self, report: ResolutionReport) -> MemoryRecord:
        rec = MemoryRecord(
            incident_id=report.incident_id,
            timestamp=datetime.now(UTC).isoformat(),
            diagnosed_service=report.diagnosed_service,
            diagnosed_fault=report.diagnosed_fault,
            action_type=report.action.action_type if report.action else None,
            action_target=report.action.target if report.action else None,
            resolved=report.resolved,
            detail=report.verification.detail if report.verification else "",
        )
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO incidents (incident_id, timestamp, diagnosed_service, "
                "diagnosed_fault, action_type, action_target, resolved, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rec.incident_id,
                    rec.timestamp,
                    rec.diagnosed_service,
                    rec.diagnosed_fault,
                    rec.action_type,
                    rec.action_target,
                    int(rec.resolved),
                    rec.detail,
                ),
            )
        return rec

    def find_similar(
        self,
        service: str | None,
        fault: str | None,
        *,
        limit: int = 5,
        resolved_only: bool = False,
    ) -> list[MemoryRecord]:
        """Past incidents with the same diagnosed service and fault type.

        ``resolved_only`` (Phase 15): only incidents whose remediation was VERIFIED
        to recover the system. An unverified or failed resolution is not a
        precedent, and recalling it as one would reinforce a wrong diagnosis."""
        sql = "SELECT * FROM incidents WHERE diagnosed_service IS ? AND diagnosed_fault IS ?"
        if resolved_only:
            sql += " AND resolved = 1"
        with self._connect() as conn:
            rows = conn.execute(
                sql + " ORDER BY row_id DESC LIMIT ?", (service, fault, limit)
            ).fetchall()
        return [self._to_record(r) for r in rows]

    def recent(self, limit: int = 20) -> list[MemoryRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents ORDER BY row_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._to_record(r) for r in rows]

    @staticmethod
    def _to_record(row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            incident_id=row["incident_id"],
            timestamp=row["timestamp"],
            diagnosed_service=row["diagnosed_service"],
            diagnosed_fault=row["diagnosed_fault"],
            action_type=row["action_type"],
            action_target=row["action_target"],
            resolved=bool(row["resolved"]),
            detail=row["detail"] or "",
        )
