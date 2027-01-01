// AUTO-GENERATED from benchmarks/live/heldout_run1/report.json and benchmarks/phase15/offline_eval.json by
// `python -m opspilot_ai.evaluation.frontend`. Do not edit by hand.
import type { HeldoutRow } from './data';

export const heldout: HeldoutRow[] = [
  { id: "evidence_router", name: "Evidence router", sub: "V1+ → gate → one LLM call → V4e", correct: 51, cases: 54, ciLow: 84.9, ciHigh: 98.1, falseAlarms: 0, healthyCases: 17, llmCalls: 1.06, costPerCase: 0.00047, router: true },
  { id: "evidence_router_a2a", name: "Evidence router (A2A)", sub: "V1+ → gate → one LLM call → V5e", correct: 51, cases: 54, ciLow: 84.9, ciHigh: 98.1, falseAlarms: 0, healthyCases: 17, llmCalls: 1.06, costPerCase: 0.00055, router: false },
  { id: "v1_log_rules", name: "V1+ · Log rules", sub: "no LLM · metrics + log signatures", correct: 49, cases: 54, ciLow: 80.1, ciHigh: 96.0, falseAlarms: 0, healthyCases: 17, llmCalls: 0.0, costPerCase: 0.0, router: false },
  { id: "v4e_evidence_gated", name: "V4e · Evidence-gated", sub: "V4 + deterministic evidence gate", correct: 47, cases: 54, ciLow: 75.6, ciHigh: 93.6, falseAlarms: 0, healthyCases: 17, llmCalls: 3.69, costPerCase: 0.00155, router: false },
  { id: "v1", name: "V1 · Deterministic", sub: "no LLM · graph-walk RCA", correct: 45, cases: 54, ciLow: 71.3, ciHigh: 91.0, falseAlarms: 0, healthyCases: 17, llmCalls: 0.0, costPerCase: 0.0, router: false },
  { id: "llm_single", name: "LLM · single call", sub: "one structured call · no tools/loop", correct: 44, cases: 54, ciLow: 69.2, ciHigh: 89.6, falseAlarms: 2, healthyCases: 17, llmCalls: 1.0, costPerCase: 0.0005, router: false },
  { id: "v5e_evidence_gated", name: "V5e · Evidence-gated A2A", sub: "V5 + deterministic evidence gate", correct: 44, cases: 54, ciLow: 69.2, ciHigh: 89.6, falseAlarms: 0, healthyCases: 17, llmCalls: 3.69, costPerCase: 0.00159, router: false },
  { id: "v2_single_agent", name: "V2 · Single agent", sub: "LangChain · tool loop", correct: 34, cases: 54, ciLow: 49.6, ciHigh: 74.6, falseAlarms: 17, healthyCases: 17, llmCalls: 4.52, costPerCase: 0.00182, router: false },
  { id: "multi_tier_router", name: "Original multi-tier router", sub: "V1 → V3 → V4", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 1.07, costPerCase: 0.00043, router: false },
  { id: "adaptive_router_v4", name: "Original router (V4)", sub: "V1 → escalate to V4", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 2.0, costPerCase: 0.0007, router: false },
  { id: "adaptive_router", name: "Original router", sub: "V1 → escalate when unsure", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 2.22, costPerCase: 0.00089, router: false },
  { id: "v5_a2a", name: "V5 · A2A agents", sub: "V4 split across remote agents", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 4.26, costPerCase: 0.00161, router: false },
  { id: "v4_langgraph", name: "V4 · LangGraph", sub: "parallel + critic, no evidence gate", correct: 30, cases: 54, ciLow: 42.4, ciHigh: 68.0, falseAlarms: 17, healthyCases: 17, llmCalls: 4.19, costPerCase: 0.00159, router: false },
  { id: "v3_sequential", name: "V3 · Sequential", sub: "fixed specialist pipeline", correct: 27, cases: 54, ciLow: 37.1, ciHigh: 62.9, falseAlarms: 17, healthyCases: 17, llmCalls: 2.0, costPerCase: 0.00073, router: false }
];
