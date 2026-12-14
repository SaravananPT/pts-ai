# 13. API rate limiting and backpressure. Status: implemented (process-local)

**Problem.** One `/diagnose` call can mean up to 7 LLM calls on a free-tier
quota (15 RPM). Without limits, one client can exhaust the quota for everyone,
and unbounded queuing makes latency unbounded.

## Source

- `api/limits.py`:
  - `TokenBucketLimiter(rate_per_minute, burst, clock)`, where
    `try_acquire(identity)` returns `(allowed, retry_after_s)`;
  - `ConcurrencyGate(limit)`.
  Both are thread-safe, with an injectable clock for tests.
- `api/app.py::protect` middleware. Its order: exempt paths → size → rate →
  concurrency → handler.

## Real behaviour (`examples.json`: 60/min, burst 3, fake clock)

```
5 immediate requests -> allow, allow, allow, 429 Retry-After 1s, 429 Retry-After 1s
after 2 s            -> allow   (1 token/s refill)
```

HTTP responses (tested in `tests/test_api_limits.py`, 6 tests):

| Condition | Status | Body / header |
|---|---|---|
| Bucket empty | 429 | `{"detail": "rate limit exceeded"}`, `Retry-After: <s>` |
| More than 2 concurrent diagnoses | 429 | `{"detail": "too many concurrent diagnoses; retry shortly"}`, `Retry-After: 5` |
| Body over 64 KiB | 413 | `request body too large` |
| POST without Content-Length (chunked) | 411 | `Content-Length required` |
| `/health`, `/ready`, `/metrics` | exempt | probes and scrapes are never throttled |

**Identity.** `role:approver` or `role:operator` (only when the key is
*valid*; an invalid key can't claim a role's bucket), else `ip:<host>`.
`proxy_headers=False`, so `X-Forwarded-For` can't be spoofed to get a fresh bucket.
CORS is the outermost middleware, so the browser can read 429s.

## Configuration

| Setting | Default | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `OPSPILOT_API_RATE_PER_MINUTE` | 60 | Inference/API configuration |
| `OPSPILOT_API_BURST` | 20 | Inference/API configuration |
| `OPSPILOT_API_MAX_CONCURRENT_DIAGNOSES` | 2 | Retrieval/system hyperparameter (capacity) |
| `OPSPILOT_API_MAX_BODY_BYTES` | 65536 | Operational configuration |

## Design decisions and alternatives

- **Reject (429) rather than queue.** A queue hides overload and grows latency
  without bound. Retry-After gives clients the backoff.
- **A token bucket**, not a fixed window: it allows short bursts without the
  boundary double-spend of fixed windows.
- **Process-local.** N replicas means N× the limit. The multi-replica design is
  a shared atomic counter (Redis `INCR`/Lua, or the gateway's limiter). **Not
  built**: one process locally, and adding Redis only for this was ruled out.
  Documented in the module docstring.
- **A gateway (Envoy, Kong, API Gateway)** would be the production place for
  per-IP limits. The in-app limiter still knows *roles*, which a gateway doesn't.

## Edge cases

- A clock going backwards: refill uses a monotonic clock.
- An unknown identity: its own IP bucket.
- An approver flooding: has its own bucket, so it can't starve operators.

## Interview Q&A

- **How does this protect the LLM quota?** The concurrency cap bounds in-flight
  diagnoses, and the LLM client's own RPM limiter paces the calls. The API
  limit stops one caller from monopolising both.
- **What changes with 3 replicas?** The effective limit triples. Move the bucket
  to a shared store, or into the gateway.
