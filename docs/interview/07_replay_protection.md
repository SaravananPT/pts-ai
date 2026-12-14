# 7. Shared replay protection. Status: implemented (single host or shared volume)

**Problem.** The original jti cache lived in process memory. Two replicas of an
agent (or one restart) meant a captured token could be replayed against
another replica.

## Source

- `a2a/auth.py`:
  - the `ReplayStore` Protocol;
  - `ReplayCache` (in-memory, single process);
  - `SqliteReplayCache(path, max_entries=100_000)`.
- `settings.a2a.replay_db` enables it in `agent_server.build_app`.

## Real behaviour (`examples.json`)

Two `TokenVerifier`s (replicas) share one SQLite file:

1. Replica A verifies the token → accepted.
2. Replica B gets the same token → **401 "token replayed (jti already used)"**.

## Internal working (atomic check-and-store)

```sql
BEGIN IMMEDIATE;                         -- take the write lock up front
DELETE FROM jti WHERE exp < :now;        -- purge expired entries
SELECT count(*) ...  >= max_entries  ->  503 (capacity, fail closed)
INSERT INTO jti(jti, exp) VALUES (...);  -- PRIMARY KEY: a duplicate raises IntegrityError
COMMIT;                                  -- IntegrityError -> 401 "token replayed"
```

- WAL mode and `busy_timeout` serialize concurrent writers.
- Any `sqlite3.Error` → **503 "replay store unavailable"**. It never falls back
  to accepting the token.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `max_entries` | 100,000 | Retrieval/system hyperparameter (capacity) |
| Entry lifetime | the token's `exp` (≤300 s) | System hyperparameter |
| `OPSPILOT_A2A__REPLAY_DB` | path (shared volume) | Operational configuration |

## Design decisions and alternatives

- **SQLite, not Redis.** It is already a dependency and gives atomicity through
  a PRIMARY KEY plus an immediate transaction. Redis (`SET NX EX`) is the
  multi-host answer, but adding it only to say "Redis" was explicitly ruled out.
- **Fail closed.** Availability is traded for security: if the store is down,
  authenticated calls are refused (503).

## Edge cases

- **Racing replicas:** tested with **8 processes and one jti → exactly 1 accepted**.
- **Store full:** 503 until expired entries are purged.
- **Expired token:** rejected by `exp` before the store is touched.

## Limitations

The store is shared only by processes that can open the same file: one host, or
a shared volume. Replicas on different hosts need a networked store. That is
**proposed, not built**.

## Interview Q&A

- **Why is `BEGIN IMMEDIATE` important?** A deferred transaction takes the write
  lock only at the INSERT, so two readers could both see "not present". The
  PRIMARY KEY would still save you, but IMMEDIATE also makes the capacity check
  and the purge consistent.
- **Why not just shorten the TTL?** A shorter TTL shrinks the replay window but
  doesn't close it. The jti closes it.
