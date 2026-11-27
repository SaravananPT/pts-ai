# ADR-0001: LiteLLM as the unified LLM interface

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 1

## Problem

OpsPilot AI must call LLMs for agent reasoning, but the project needs to switch
providers freely (initially no AWS/Bedrock access; a free Gemini key is used for
development) and must benchmark architectures under *equivalent* model
configurations. Hardcoding one vendor's SDK into agents would couple the entire
system to that vendor and make provider swaps a code change.

## Decision

Use **LiteLLM** as the single interface to every LLM provider. All model calls
go through one `LiteLLMClient` behind an `LLMClient` abstraction. Provider and
model are selected from configuration, never hardcoded in agents or tools.

## Alternatives considered

1. **Call each provider's native SDK directly** (`google-generativeai`,
   `anthropic`, `openai`, `boto3`). Rejected: N SDKs, N code paths, N retry/cost
   quirks; swapping providers means touching call sites.
2. **Hand-rolled thin HTTP adapters per provider.** Rejected: reinvents
   LiteLLM's normalization, cost tables, and streaming; ongoing maintenance for
   no differentiating value.
3. **LangChain chat model wrappers only.** Partially used later (V2/V4 use
   LangChain/LangGraph), but LangChain's model layer is heavier and less
   convenient for raw cost/token accounting and for V1/V3 paths that don't want
   the full framework. LiteLLM stays the common denominator; LangChain can wrap
   LiteLLM where needed.

## Trade-offs

- **For:** one call signature, built-in cost tables, broad provider coverage,
  consistent exceptions, easy mock substitution, clean token/cost tracking.
- **Against:** an extra dependency and abstraction layer; LiteLLM's model-id
  conventions must be respected (handled in `provider.py`); occasional lag
  adopting brand-new models (mitigated by env-configurable model ids and
  pass-through of fully-qualified ids).

## Failure behavior

If LiteLLM raises a transient error (timeout, rate limit, connection, 5xx), the
client retries with exponential backoff. Non-transient errors (auth, bad
request) fail fast and surface to the caller. If a provider is unavailable, the
operator switches provider via env with no code change. The `mock` provider
guarantees the system remains testable with zero external dependencies.

## How we measure effectiveness

- Provider swap requires **zero code changes** (env only) — verified by tests
  covering multiple providers through the same path.
- Token/cost tracking is available uniformly across providers
  (`LLMResponse.usage`, `cost_usd`, `UsageTotals`), feeding Phase 7 benchmarks.
