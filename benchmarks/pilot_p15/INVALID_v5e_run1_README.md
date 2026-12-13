# INVALID: v5e pilot run 1 (kept for transparency, excluded from results)

Every A2A delegation failed (`a2a_failures=2` on all 10 cells). The specialist
containers raised `Missing Gemini API key` before sending any request, because
the compose env allowlist set `GEMINI_API_KEY=""`. `build_chat_model` used
`os.environ.setdefault`, which keeps an existing empty value. Fixed in code and
in compose.

What this run does show:
- The safety property held: no diagnosis reached VALIDATED with failed
  delegations.
- The orchestrator's RCA alone, on the shared evidence and assessment block,
  answered all 10 cases correctly. This suggests the specialists may add little
  accuracy on these cases. This is an observation, not a measurement of v5e.

API usage: 17 orchestrator calls (the specialist calls failed before any HTTP
request).

# INVALID: v5e retry of p15-dev-015 (`INVALID_v5e_dev015_retry_a2a_failed.jsonl`)

Both delegations returned **401 Unauthorized**. The retry ran in a new shell
without the per-run `OPSPILOT_A2A__JWT_SECRET` the agents were started with, so
the orchestrator sent no valid token. JWT auth failed closed as designed, and the
degraded diagnosis was not VALIDATED. 1 orchestrator call; no specialist calls.
Not retried again: the pilot's call allowance was nearly used.
