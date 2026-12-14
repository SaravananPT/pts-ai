"""Global provider-quota gate shared by every OpsPilot process (Phase 15 campaign).

The free-tier quota is per *project*, so the orchestrator, both A2A specialist
agents and the API must draw on ONE budget. Each process opens the same SQLite
file (``OPSPILOT_LLM__QUOTA_DB``); every provider attempt first *reserves* a row
under an exclusive transaction, which makes the limits hold across processes and
restarts:

* minimum interval between any two attempts (default 5 s);
* attempts per rolling minute (default 12);
* input tokens per rolling minute (default 200,000; actual usage is recorded
  after each call, and the next call waits if the window is full);
* attempts per **Pacific** day (free-tier RPD resets at midnight PT; default 480
  = 500 minus a 20-request safety buffer). Reaching it raises
  :class:`DailyQuotaExhaustedError`, which is never retried.

A reservation is the count: failed and retried attempts consume quota exactly
like successful ones. Only processes configured with the same file are
coordinated; other users of the project are not visible, so the campaign also
stops on any provider 429.

Shared through a host file, so all coordinated processes must run on the host
(SQLite locking across a VM boundary such as a Docker bind mount on macOS is not
relied on). The live campaign therefore runs its A2A agents as host processes.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_PT = ZoneInfo("America/Los_Angeles")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    pt_day TEXT NOT NULL,
    source TEXT NOT NULL,
    ok INTEGER,            -- NULL while in flight, 1 success, 0 failure
    in_tokens INTEGER NOT NULL DEFAULT 0,
    out_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS attempts_day ON attempts(pt_day);
CREATE INDEX IF NOT EXISTS attempts_ts ON attempts(ts);
"""


class DailyQuotaExhaustedError(Exception):
    """The per-Pacific-day attempt cap is reached; resume after midnight PT."""


def pacific_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, _PT).strftime("%Y-%m-%d")


class QuotaGate:
    def __init__(
        self,
        path: Path | str,
        *,
        min_interval_s: float = 5.0,
        rpm: int = 12,
        input_tpm: int = 200_000,
        daily_cap: int = 480,
        source: str = "orchestrator",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = str(path)
        self.min_interval_s = min_interval_s
        self.rpm = rpm
        self.input_tpm = input_tpm
        self.daily_cap = daily_cap
        self.source = source
        self._clock = clock
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # WAL is persistent in the file; switching to it needs a brief exclusive
        # lock, so several processes starting together retry instead of failing.
        for attempt in range(20):
            try:
                with self._connect() as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.executescript(_SCHEMA)
                break
            except sqlite3.OperationalError:
                if attempt == 19:
                    raise
                time.sleep(0.1 * (attempt + 1))

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.execute("PRAGMA busy_timeout=30000")  # before anything that takes a lock
        return db

    def _try_reserve(self, est_tokens: int) -> tuple[int | None, float]:
        """Reserve one attempt if every limit allows it now. Returns (row id, 0)
        on success or (None, seconds to wait). Raises DailyQuotaExhaustedError."""
        now = self._clock()
        day = pacific_day(now)
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            (used_today,) = db.execute(
                "SELECT count(*) FROM attempts WHERE pt_day=?", (day,)
            ).fetchone()
            if used_today >= self.daily_cap:
                db.execute("COMMIT")
                raise DailyQuotaExhaustedError(
                    f"daily cap {self.daily_cap} reached for Pacific day {day}"
                )
            (last_ts,) = db.execute("SELECT max(ts) FROM attempts").fetchone()
            window = db.execute(
                "SELECT ts, in_tokens FROM attempts WHERE ts > ? ORDER BY ts", (now - 60,)
            ).fetchall()
            waits = [0.0]
            if last_ts is not None:
                waits.append(last_ts + self.min_interval_s - now)
            if len(window) >= self.rpm:
                waits.append(window[len(window) - self.rpm][0] + 60 - now)
            tokens = sum(t for _, t in window)
            if window and tokens + est_tokens > self.input_tpm:
                waits.append(window[0][0] + 60 - now)
            wait = max(waits)
            if wait > 0:
                db.execute("COMMIT")
                return None, wait
            cur = db.execute(
                "INSERT INTO attempts (ts, pt_day, source) VALUES (?, ?, ?)",
                (now, day, self.source),
            )
            db.execute("COMMIT")
            return int(cur.lastrowid or 0), 0.0
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    async def acquire(self, est_tokens: int = 0) -> int:
        """Block until one attempt may be sent; returns its reservation id."""
        while True:
            row, wait = self._try_reserve(est_tokens)
            if row is not None:
                return row
            await asyncio.sleep(min(wait, 30.0) + 0.05)

    def record(self, row: int, *, ok: bool, in_tokens: int = 0, out_tokens: int = 0) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE attempts SET ok=?, in_tokens=?, out_tokens=? WHERE id=?",
                (int(ok), in_tokens, out_tokens, row),
            )

    def used_today(self) -> int:
        with self._connect() as db:
            (n,) = db.execute(
                "SELECT count(*) FROM attempts WHERE pt_day=?", (pacific_day(self._clock()),)
            ).fetchone()
        return int(n)

    def summary_total(self) -> int:
        with self._connect() as db:
            (n,) = db.execute("SELECT count(*) FROM attempts").fetchone()
        return int(n)

    def reserved_placeholders(self) -> int:
        """Rows that block quota without being provider calls (source pre-campaign*)."""
        with self._connect() as db:
            (n,) = db.execute(
                "SELECT count(*) FROM attempts WHERE source LIKE 'pre-campaign%'"
            ).fetchone()
        return int(n)

    def remaining_today(self) -> int:
        return max(0, self.daily_cap - self.used_today())

    def summary(self) -> dict[str, object]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT pt_day, source, count(*), sum(ok=1), sum(ok=0), sum(ok IS NULL), "
                "sum(in_tokens), sum(out_tokens) FROM attempts GROUP BY pt_day, source"
            ).fetchall()
        days: dict[str, dict[str, object]] = {}
        for day, src, n, ok, failed, inflight, tin, tout in rows:
            days.setdefault(day, {})[src] = {
                "attempts": n,
                "ok": ok or 0,
                "failed": failed or 0,
                "unrecorded": inflight or 0,
                "in_tokens": tin or 0,
                "out_tokens": tout or 0,
            }
        return {"daily_cap": self.daily_cap, "by_pacific_day": days}
