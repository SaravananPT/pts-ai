// AUTO-GENERATED from benchmarks/live/heldout_run1/report.json and benchmarks/phase15/offline_eval.json by
// `python -m opspilot_ai.evaluation.frontend`. Do not edit by hand.
import type { HeldoutRow } from './data';

export const heldout: HeldoutRow[] = [
  { id: "evidence_router", name: "PTS AI, final version", sub: "free rules → one AI call → agent team", correct: 51, cases: 54, ciLow: 84.9, ciHigh: 98.1, falseAlarms: 0, healthyCases: 17, llmCalls: 1.06, costPerCase: 0.00047, router: true, main: true },
  { id: "evidence_router_a2a", name: "Final version, using V5e", sub: "agents run as separate services", correct: 51, cases: 54, ciLow: 84.9, ciHigh: 98.1, falseAlarms: 0, healthyCases: 17, llmCalls: 1.06, costPerCase: 0.00055, router: false, main: false },
  { id: "v1_log_rules", name: "Simple rules (V1+)", sub: "no AI", correct: 49, cases: 54, ciLow: 80.1, ciHigh: 96.0, falseAlarms: 0, healthyCases: 17, llmCalls: 0.0, costPerCase: 0.0, router: false, main: true },
  { id: "v4e_evidence_gated", name: "Agent team + evidence check (V4e)", sub: "used inside the final version", correct: 47, cases: 54, ciLow: 75.6, ciHigh: 93.6, falseAlarms: 0, healthyCases: 17, llmCalls: 3.69, costPerCase: 0.00155, router: false, main: true },
  { id: "v1", name: "Basic rules (V1)", sub: "no AI, metrics only", correct: 45, cases: 54, ciLow: 71.3, ciHigh: 91.0, falseAlarms: 0, healthyCases: 17, llmCalls: 0.0, costPerCase: 0.0, router: false, main: false },
  { id: "llm_single", name: "One AI call", sub: "no tools, no agents", correct: 44, cases: 54, ciLow: 69.2, ciHigh: 89.6, falseAlarms: 2, healthyCases: 17, llmCalls: 1.0, costPerCase: 0.0005, router: false, main: true },
  { id: "v5e_evidence_gated", name: "V5 + evidence check (V5e)", sub: "V4e over the A2A protocol", correct: 44, cases: 54, ciLow: 69.2, ciHigh: 89.6, falseAlarms: 0, healthyCases: 17, llmCalls: 3.69, costPerCase: 0.00159, router: false, main: false },
  { id: "v2_single_agent", name: "One agent with tools (V2)", sub: "no evidence check", correct: 34, cases: 54, ciLow: 49.6, ciHigh: 74.6, falseAlarms: 17, healthyCases: 17, llmCalls: 4.52, costPerCase: 0.00182, router: false, main: true },
  { id: "multi_tier_router", name: "Old router, 3 levels", sub: "V1, then V3, then V4", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 1.07, costPerCase: 0.00043, router: false, main: false },
  { id: "adaptive_router_v4", name: "Old router, using V4", sub: "V1 first, then V4", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 2.0, costPerCase: 0.0007, router: false, main: false },
  { id: "adaptive_router", name: "Old router, using V2", sub: "V1 first, then V2", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 2.22, costPerCase: 0.00089, router: false, main: false },
  { id: "v5_a2a", name: "Agent team as separate services (V5)", sub: "V4 over the A2A protocol", correct: 31, cases: 54, ciLow: 44.2, ciHigh: 69.7, falseAlarms: 17, healthyCases: 17, llmCalls: 4.26, costPerCase: 0.00161, router: false, main: false },
  { id: "v4_langgraph", name: "Agent team (V4)", sub: "no evidence check", correct: 30, cases: 54, ciLow: 42.4, ciHigh: 68.0, falseAlarms: 17, healthyCases: 17, llmCalls: 4.19, costPerCase: 0.00159, router: false, main: true },
  { id: "v3_sequential", name: "Agents in a fixed order (V3)", sub: "no evidence check", correct: 27, cases: 54, ciLow: 37.1, ciHigh: 62.9, falseAlarms: 17, healthyCases: 17, llmCalls: 2.0, costPerCase: 0.00073, router: false, main: false }
];
