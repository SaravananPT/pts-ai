# ADR-0007: Langfuse for LLM observability (via LiteLLM, opt-in, cloud)

- **Status:** Accepted
- **Date:** 2026-11-28
- **Phase:** 6 (observability)

## Problem

We need visibility into LLM behavior — per-call tokens, latency, cost, inputs/
outputs, and errors — across V2/V3/V4 and the router, without standing up a
heavyweight local observability stack on an 8 GB machine.

## Decision

Use **Langfuse** (managed cloud, free tier) wired through **LiteLLM's native
Langfuse callback**. Because the entire stack — the direct `LiteLLMClient` and
the LangChain agents (`ChatLiteLLM`) — routes through LiteLLM, registering the
callback **once per process** traces *every* LLM call with **zero per-call
instrumentation**. Enabled only when both Langfuse keys are present
(`configure_observability`), so the default/offline/CI paths are unaffected.

## Alternatives considered

- **Self-hosted Langfuse + Postgres + ClickHouse.** Rejected: multiple local
  services; no room on 8 GB. The cloud free tier gives the same traces for free.
- **OpenTelemetry + Grafana Tempo/Loki + collector.** Rejected for now: a whole
  local stack to run and maintain; heavy for the value at this scale. Our sim
  already exposes Prometheus metrics + structured logs; Langfuse adds the
  LLM-specific view those don't.
- **Hand-rolled logging of prompts/responses.** We already log token/cost via
  `UsageTotals`; Langfuse adds trace visualization, nesting, and search for free.

## Trade-offs

- **For:** zero local footprint, one-line enablement, traces all providers
  uniformly (it's below the LiteLLM boundary), free tier, opt-in.
- **Against:** sends prompt/response data to a third-party cloud (acceptable for
  a demo/portfolio; for sensitive data, self-host or disable). A new client
  dependency (`langfuse`), but no running service.

## Failure behavior

If keys are absent, tracing is simply off — no effect on behavior. If Langfuse is
unreachable, LiteLLM's callback failures are non-fatal to the LLM call itself.
Keys are provided via `LANGFUSE_*` env vars (never logged; `SecretStr` in settings).

## How we measure effectiveness

With keys set, every benchmark/API/resolution LLM call appears as a trace in the
Langfuse project (tokens, latency, cost, I/O). Unit tests assert the callback is
registered when enabled, is a no-op when disabled, is idempotent, and that keys
never appear in settings `repr`.
