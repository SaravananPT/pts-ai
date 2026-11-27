# ADR-0006: SQLite for persistent incident memory (not Postgres/pgvector yet)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 5b

## Problem

The system should remember past incidents and their resolutions so it can
recognize a recurring problem and recall what worked (the Knowledge-agent
capability). We need durable storage on an 8 GB local machine without standing
up heavyweight services prematurely.

## Decision

Back long-term incident memory with **SQLite** (Python stdlib `sqlite3`), behind
an `IncidentMemory` interface: `record(report)`, `find_similar(service, fault)`,
`recent()`. Retrieval is exact-match on diagnosed `(service, fault)` for now.

## Alternatives considered

- **Postgres + pgvector** (the eventual target for semantic recall). Rejected
  *for now*: an extra always-on service and ~hundreds of MB RAM for a dataset
  that is currently tiny and whose retrieval need is exact-match, not semantic.
  The `IncidentMemory` interface is the seam to swap in later with no caller change.
- **In-memory dict.** Rejected: not durable across runs; the whole point is
  long-term memory.
- **JSON file.** Rejected: no indexed queries; SQLite is stdlib, transactional,
  and query-ready for the same effort.

## Trade-offs

- **For:** zero extra services, durable, transactional, trivial footprint, fast
  for local scale, stdlib-only (no new dependency).
- **Against:** exact-match retrieval only (no semantic similarity yet); not a
  networked multi-writer store. Both are acceptable at current scale and are the
  explicit upgrade path (pgvector) when semantic recall or a shared store is needed.

## Failure behavior

The DB file lives under `data/local/` (gitignored). A missing file is created on
first use. Memory is strictly additive and optional — the resolution pipeline
takes `memory` as an optional dependency, so the system runs identically without it.

## How we measure effectiveness

Unit tests cover record/recent/find_similar/persistence. In the live resolution
demo, running the same scenario twice produces a `recall` audit entry on the
second run ("N similar past incidents; last resolved via restart …"), showing the
memory is consulted during diagnosis.
