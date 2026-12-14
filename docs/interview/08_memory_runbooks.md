# 8. Durable incident memory and runbook retrieval. Status: implemented (keyword); semantic/hybrid retrieval deferred, with evidence

**Problem.** Operators want precedent ("we've seen payment latency before; the
fix was X") and the right runbook. Two risks: precedent that never actually
worked, and memory leaking labelled answers into evaluation.

## Source

- `memory/store.py::IncidentMemory`: SQLite. `record(report)`,
  `find_similar(service, fault, limit=5, resolved_only=False)` and `recent()`.
- `remediation/pipeline.py`: **after** diagnosis, it recalls
  `find_similar(top.service, top.fault_type, resolved_only=True)`. Only
  VERIFIED resolutions are presented as precedent.
- `knowledge/runbooks.py`: 5 fault-keyed runbooks (`rb-cpu` was added in
  Phase 15) with keyword scoring.
- `evaluation/retrieval_eval.py` (CI gate) and
  `tests/test_retrieval_memory.py` (including an AST-based leakage guard).

## Raw input → intermediate → output

- **Query.** The pipeline's actual query: the V1+ diagnosis (`fault_type` plus
  rationale), e.g. `payment-service/latency`.
- **Intermediate.** Runbooks ranked by fault-type match, then keyword overlap.
- **Output.** `rb-latency` at rank 1. Precedent: the last N incidents with the
  same service and fault **and `resolved = 1`**.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights / embeddings | none | Learned: not applicable |
| Ranking | fault match, then keyword overlap | Retrieval hyperparameter |
| `limit` (precedents) | 5 | Retrieval hyperparameter |
| `resolved_only` | True in the pipeline | Retrieval/system hyperparameter (safety) |
| Memory DB path | `data/memory.db` | Operational configuration |

## Evaluation (`retrieval_eval.json`, 74 incident cases)

| | dev P@1 | dev MRR | held-out P@1 | held-out MRR |
|---|---|---|---|---|
| Oracle query (true fault), **before** `rb-cpu` | 0.919 | – | 0.946 | – |
| Oracle query, **after** | **1.0** | 1.0 | **1.0** | 1.0 |
| Pipeline query (V1+ diagnosis) | 0.811 | 0.879 | 0.892 | 0.931 |

The remaining pipeline misses are **diagnosis errors** feeding the query, not
retriever errors: the oracle ceiling is 1.0.

## Decisions: what was built and what wasn't

- **Semantic or hybrid retrieval: deferred, with evidence.** 5 fault-keyed
  documents, and keyword retrieval already reaches P@1 = 1.0 when given the
  right fault. Embeddings could only help by compensating for a wrong diagnosis,
  which would hide a diagnosis error behind a lucky document. They become worth
  it with hundreds of free-text runbooks or postmortems; then compare BM25,
  dense and hybrid (RRF) on the same P@1/MRR harness.
- **Effect of memory on diagnosis quality: zero by construction.** Recall
  happens *after* the hypothesis is chosen and only informs the operator. An
  AST test fails if `architectures`, `evaluation`, `routing` or `guardrails`
  ever import `opspilot_ai.memory`, which is the leakage guard.
- **Verified-only recall.** A failed or unverified fix is not precedent.

## Edge cases

- No precedent → the step is skipped.
- Unknown fault → no runbook (abstention, not a guess).
- A healthy case is never evaluated for runbook relevance.

## Interview Q&A

- **Why not use memory to improve diagnosis?** Answers would be biased toward
  past labels, and evaluation would leak unless the split is strictly temporal.
  If added, the evaluation must replay incidents in time order with memory
  frozen at each point.
- **How do you know retrieval isn't the bottleneck?** The oracle-vs-pipeline
  split: the ceiling is 1.0, so the gap is diagnosis.
