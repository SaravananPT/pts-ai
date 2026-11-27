# ADR-0002: Provider-independent, env-driven LLM configuration (Gemini first)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 1
- **Supersedes:** the original spec's assumption of AWS Bedrock as the LLM backend.

## Problem

The original design assumed AWS Bedrock. The operator does not currently have
Bedrock access but does have a Claude subscription and can obtain a free Google
Gemini API key. The system must therefore run with **no AWS account**, start on
a **free-tier model**, and still allow switching to any provider later —
including Bedrock — without rework. It must also respect free-tier rate limits
and never make billable calls without approval.

## Decision

LLM provider and model are chosen **entirely from environment variables**,
resolved once in typed `Settings`. A provider registry (`llm/provider.py`) is
the single place provider-specific strings live.

- **Default provider/model:** `gemini` / `gemini-flash-lite-latest` — free
  tier, supports tool calling and JSON structured output. (Empirically, the
  pinned `gemini-2.5-flash` returns 404 `generateContent` on the dev project
  even though it appears in `ListModels`; the `*-latest` alias resolves
  reliably. Model id is env-overridable, so this is a config value, not code.)
- **Configurable providers:** `gemini`, `anthropic`, `openai`, `groq`,
  `openrouter`, `bedrock`, plus an offline `mock`.
- **No provider slug or model id is hardcoded** in agents, tools, or
  orchestration code.
- **Free-tier friendliness:** a client-side requests-per-minute limiter
  (default 15 RPM, matching Gemini Flash free tier) and avoidance of
  unnecessary LLM calls.
- **Keys from env only**, as `SecretStr`; Bedrock uses the AWS credential
  provider chain. No key is committed or logged.
- **No billable call without operator approval**; the default test path uses the
  `mock` provider and runs fully offline.

Model capabilities and free-tier limits were verified against current public
documentation at the time of writing (Gemini free tier: tool calling +
structured output supported; ~15 RPM / ~1,500 requests/day for Flash). Model ids
are env-overridable so newer models (e.g. a newer Gemini Flash) can be adopted
without code change.

## Alternatives considered

1. **Keep Bedrock-only.** Rejected: blocks the operator entirely (no access).
2. **Hardcode Gemini.** Rejected: re-creates vendor lock-in; contradicts the
   benchmarking requirement for equivalent configs across providers.
3. **A config file instead of env vars.** Rejected for secrets (keys belong in
   env/secret stores, not files); non-secret config still flows through the same
   typed `Settings`, which also reads `.env` for local convenience.

## Trade-offs

- **For:** zero-cost start, no cloud account, trivial provider swaps, safe
  secret handling, benchmarking across providers, offline CI.
- **Against:** free-tier rate limits constrain throughput (mitigated by the
  limiter and by preferring deterministic paths); different providers have
  slightly different capabilities (mitigated by capability checks before relying
  on a feature, and by the abstraction isolating differences).

## Failure behavior

Missing/invalid key → fail fast with a clear error (no silent fallback to a
billable path). Provider outage → switch provider via env. Rate-limit pressure
→ the limiter spaces calls; transient `RateLimitError` is retried with backoff.

## How we measure effectiveness

- Switching `OPSPILOT_LLM__PROVIDER` / `__MODEL` changes behavior with **no code
  edit** (covered by `test_settings.py`, `test_provider.py`, `test_factory.py`).
- No secret appears in logs or `repr` (covered by a settings test).
- Benchmarks (Phase 7) compare providers/models through the identical path.
