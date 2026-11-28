# ADR-0004: LangGraph for V4 (over CrewAI / AutoGen / no framework)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 4b

## Problem

V4 needs a *stateful, parallel* multi-agent architecture with a critic and
bounded re-investigation. Several frameworks could implement this: CrewAI,
Microsoft AutoGen, LangGraph — or hand-written orchestration.

## Decision

Use **LangGraph** for V4. Use **no framework** for V3 (a plain sequential loop)
and V1/V2, reaching for the graph framework only where its features are actually
needed.

## Alternatives considered

- **CrewAI** — high-level "roles + tasks + crew" abstraction. *Fastest to
  prototype* a role-based team, but it abstracts away control flow, which is
  exactly what a benchmark needs to measure (exact path, tool calls, tokens).
- **AutoGen** — conversation-centric agents (group chat, code execution). Great
  for conversational/codegen patterns, but flow *emerges* from the conversation,
  which is harder to make deterministic, auditable, and unit-testable.
- **Hand-written orchestration** — used for V1–V3. Sufficient until you need
  parallel joins, conditional routing, durable state, and loops.

## Why LangGraph for this project

1. **Benchmarking needs explicit control.** An explicit node/edge graph makes the
   execution path and state transitions measurable and reproducible; CrewAI/
   AutoGen hide this behind higher-level abstractions.
2. **The required features are LangGraph's core:** parallel fan-out/fan-in,
   conditional routing, bounded reflection loops (the critic), checkpointing, and
   human-in-the-loop interrupts (used in Phase 5). *Durability* is a property of
   the chosen checkpointer, not of LangGraph itself: the benchmark path uses an
   in-memory saver (not durable); a durable, resumable graph uses the SQLite
   saver (Phase 9, `checkpointing.py`).
3. **Auditability for a system that executes real actions.** Explicit graph +
   typed state is easier to guardrail and to test — the entire V4 graph is
   unit-tested offline with a scripted model, which is hard when control flow
   emerges from a free-form conversation.
4. **Provider independence.** Everything routes through LiteLLM; LangGraph is
   model-agnostic and composes cleanly with it.

## Trade-offs

- **For:** control, testability, the exact orchestration primitives needed,
  minimal model opinionation.
- **Against:** more boilerplate than CrewAI for simple crews; a steeper model
  than AutoGen's conversations. Mitigated by only using it for V4 — V1–V3 prove
  you don't always need a graph framework.

## Not dogmatic

LangGraph is **not** the only option and is **not** always warranted. V3 ships
with zero framework. The rule: adopt the graph framework when you genuinely need
parallelism, loops, or durable state; otherwise it is overkill.

## How we measure effectiveness

The benchmark (EVALUATION.md) compares V4 against V1–V3 on identical scenarios.
As of Phase 4b, V4's extra machinery did **not** improve accuracy on the current
scenarios — a measured reminder that framework sophistication must be justified
by incident difficulty, not assumed.
