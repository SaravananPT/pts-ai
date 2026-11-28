"""Durable SQLite checkpointing for V4's resumable graph (P1-6).

The benchmark/API path uses an in-memory saver (stateless, fast). A genuinely
*durable, resumable* graph — one whose state survives a process restart — needs a
persistent store. We use LangGraph's async SQLite saver: zero extra services,
file-backed, and consistent with the project's SQLite-only footprint (ADR-0006)
on an 8 GB machine. No PostgreSQL, no Kubernetes.

Usage (the connection lifecycle is managed by the context manager)::

    async with sqlite_checkpointer(db_path) as saver:
        v4 = V4LangGraph(model, telemetry, topology, checkpointer=saver)
        await v4.investigate(incident)   # state persisted under thread_id
    # ... process restarts ...
    async with sqlite_checkpointer(db_path) as saver:   # same file
        snap = await v4._graph.aget_state({"configurable": {"thread_id": id}})
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

DEFAULT_CHECKPOINT_DB = Path("data/local/checkpoints.db")


@asynccontextmanager
async def sqlite_checkpointer(
    db_path: Path = DEFAULT_CHECKPOINT_DB,
) -> AsyncIterator[Any]:
    """Yield a set-up :class:`AsyncSqliteSaver` bound to ``db_path``.

    The async connection is opened on enter and closed on exit; the SQLite file
    persists, so a saver opened later on the same path resumes prior state.
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
        yield saver
