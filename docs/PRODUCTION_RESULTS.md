# Production suite — live LLM comparative results (measured)

**Model:** `gemini-flash-lite-latest` (free tier). Suite: `production` (47
behavioural cases). Offline fixtures (no Docker); live LLM calls, 15 RPM paced.
Reproduce: `make bench ARCH=<id> SUITE=production --resume`. 2026-12-01.

> **Status:** `v1`, `v1_log_rules`, `llm_single`, `v3`, `v4` are **complete
> (47/47)**. `v2` reached **29/47** before the daily request quota (≈500 RPD) was
> hit — on the *easier single-mechanism prefix only* (it never reached the
> healthy / multi-cause cases), so **V2 is not yet comparable**. The adaptive
> routers (Stage 3) are **pending** the next quota window. Resumable — no
> completed case is repeated.

## Headline

| Architecture | n | Overall | Known | **Unseen** | Healthy FP | Evidence✓ | $/incident | Latency |
|---|---|---|---|---|---|---|---|---|
| V1 · deterministic | 47 | 66% | 73% | **47%** | **0%** | 100% | $0 | 0 ms |
| V1+ · log rules | 47 | **79%** | **96%** | **47%** | **0%** | 100% | $0 | 0 ms |
| llm_single · 1 call | 47 | 68% | 81% | **47%** | 25% | 72% | $0.0006 | 4.0 s |
| V3 · sequential | 47 | 53% | 73% | **35%** | 100% | 77% | $0.0008 | 7.9 s |
| V4 · LangGraph (parallel+critic) | 47 | 68% | 77% | **71%** | 100% | 79% | $0.0016 | 15.9 s |
| V2 · single agent *(partial)* | 29 | *93%* | *95%* | *86%* | *n/a* | *100%* | $0.0022 | 25.1 s |

*(V2 row is the easier 29-case prefix; not comparable — see status.)*

## Findings (objective — the simpler architecture wins overall)

1. **No LLM architecture beats the deterministic `v1_log_rules` baseline (79%) on
   overall accuracy.** The strongest *complete* LLM result ties `llm_single`/V4 at
   68%. A fixed signature table plus a metric graph-walk, at $0 and 0 ms, is the
   best overall accuracy-cost point on this suite.

2. **A single LLM call ≈ deterministic, not better.** `llm_single` (68%) barely
   edges plain V1 (66%) and loses to V1+ (79%). On **unseen** mechanisms it scores
   **exactly 47% — identical to both deterministic baselines.** One LLM call over
   the same evidence adds no measurable reasoning value here.

3. **Agentic value appears in exactly one place: V4 on *unseen* mechanisms.** V4
   (parallel specialists + critic) is the only architecture to beat deterministic
   on genuinely novel failures — **12/17 (71%) vs 47%**. But it is *worse* on known
   mechanisms (77% vs V1+'s 96%): it over-reasons where a lookup is simply right,
   so it only ties `llm_single` overall. Its edge is real but narrow, and it costs
   the most of the completed set ($0.0016/incident, ~16 s, 2320 tokens/case).

4. **Sequential multi-agent (V3) is strictly dominated.** 53% overall — *worse than
   plain V1 (66%)* — 35% on unseen, 100% healthy false positives, at $0.0008 and
   ~8 s. More agents in a fixed pipeline made things worse here. Drop it, or let the
   router never select it.

5. **LLMs are unsafe on healthy systems; deterministic is not.** On the 4 healthy
   no-op cases, V1/V1+ abstain perfectly (**0% false positives**); `llm_single`
   fabricates a root cause 25% of the time, and **V3 and V4 do so 100%** of the
   time. Evidence-correctness (does the cited evidence actually support the claim?)
   is 100% for deterministic vs 72–79% for the LLM paths. This is the dominant
   operational risk the behavioural suite surfaces — raw accuracy hides it.

## What this says about the research question

> *When does agentic AI provide measurable value beyond strong deterministic
> automation and a simple LLM call?*

On this suite, **only V4's parallel multi-agent reasoning, and only on unseen /
novel failure mechanisms** (71% vs 47%). Everywhere else — known incidents,
overall accuracy, cost, latency, and especially **safety on healthy systems** —
**strong deterministic automation (V1+) wins**, and a single LLM call adds nothing
over it. This is the exact profile the **adaptive router** targets: run the free
deterministic path, and escalate to V4 *only* when the deterministic evidence is
insufficient (likely a novel incident). Stage 3 measures whether the router
captures V4's unseen-case edge without paying its cost and false-positive risk on
everything else.

## Pending (next quota window)
- Finish **V2** (18 remaining cases — the held-out + healthy tail) for a comparable
  number.
- **Stage 3:** `router`, `router_multi`, `router4`.
- Then: regenerate the dashboard from the completed live report and finalize the
  README table.

Resume (zero repeat of completed cases):
```
make bench ARCH=v2 SUITE=production           # add --resume
uv run python -m opspilot_ai.evaluation --architecture v2          --suite production --resume
uv run python -m opspilot_ai.evaluation --architecture router      --suite production --resume
uv run python -m opspilot_ai.evaluation --architecture router_multi --suite production --resume
uv run python -m opspilot_ai.evaluation --architecture router4     --suite production --resume
```

No results are fabricated; pending rows are marked pending, not estimated.
