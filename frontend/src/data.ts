// Result sets are kept SEPARATE and must never be merged into one table (P12-6):
// they use different data and conditions and are NOT comparable.
//
//   1. heldoutRows: the headline. Frozen 54-case held-out split, one live run per
//      LLM architecture. Generated from the committed reports.
//   2. offlineFixtureRows: 100 offline DevOps fixtures, deterministic only.
//   3. historicalLive: the first 3-scenario live run. SUPERSEDED, history only.

import { heldout as heldoutRows } from "./heldout.generated";
import { benchmark as offlineFixtureRows } from "./benchmark.generated";

export interface ArchRow {
  id: string;
  name: string;
  sub: string;
  accuracy: number; // %
  latencyMs: number;
  cost: number; // USD, total across scenarios
  router?: boolean;
}

export interface HeldoutRow {
  id: string;
  name: string;
  sub: string;
  correct: number;
  cases: number;
  ciLow: number;
  ciHigh: number;
  falseAlarms: number;
  healthyCases: number;
  llmCalls: number;
  costPerCase: number;
  router: boolean;
  main: boolean;
}

export { heldoutRows };

export type BenchmarkStatus = "historical" | "current" | "pending";

export interface BenchmarkSet {
  id: string;
  title: string;
  caption: string;
  status: BenchmarkStatus;
  rows: ArchRow[];
}

const historicalLive: ArchRow[] = [
  { id: "v1", name: "V1 · Deterministic", sub: "no LLM · graph-walk RCA", accuracy: 67, latencyMs: 66, cost: 0 },
  { id: "v2", name: "V2 · Single agent", sub: "LangChain · tool loop", accuracy: 100, latencyMs: 3462, cost: 0.0051 },
  { id: "v3", name: "V3 · Sequential", sub: "fixed specialist pipeline", accuracy: 100, latencyMs: 2375, cost: 0.0025 },
  { id: "v4", name: "V4 · LangGraph", sub: "parallel + critic", accuracy: 100, latencyMs: 3861, cost: 0.0047 },
  { id: "router", name: "Adaptive router", sub: "V1 → escalate when unsure", accuracy: 100, latencyMs: 1225, cost: 0.0016, router: true },
];

export const benchmarkSets: BenchmarkSet[] = [
  {
    id: "offline-fixture",
    title: "Offline DevOps fixtures (no LLM)",
    caption:
      "100 deterministic incident fixtures at $0. V1+ scores 100% because each answer is a log signature a rule engine can match, so this set cannot show whether an LLM helps. The held-out benchmark above can.",
    status: "historical",
    rows: offlineFixtureRows,
  },
  {
    id: "historical-live",
    title: "First live run: 3 scenarios",
    caption:
      "An early run on 3 hand-written scenarios, before an answer-leakage fix. Its 100% scores are superseded by the held-out benchmark and kept only for history.",
    status: "historical",
    rows: historicalLive,
  },
];

export interface ArchCard {
  tag: string;
  title: string;
  body: string;
  control: string;
  hero?: boolean;
}

export const archCards: ArchCard[] = [
  { tag: "V1", title: "Deterministic", body: "Hand-coded graph walk over metrics. Fast, free, exact — but only for incidents someone predicted.", control: "plain Python" },
  { tag: "V1+", title: "Log rules", body: "V1 plus log-signature rules. Still no LLM, and the strongest free baseline: every AI design has to beat this.", control: "plain Python + rules" },
  { tag: "LLM ×1", title: "Single call", body: "One structured LLM call with no tools and no loop. The control that asks: is an agent even needed?", control: "one prompt" },
  { tag: "V2", title: "Single agent", body: "One LLM loops over tools, choosing what to check and when to stop.", control: "the LLM (dynamic)" },
  { tag: "V3", title: "Sequential", body: "A fixed assembly line of specialist steps, each with one narrow job.", control: "the pipeline (fixed)" },
  { tag: "V4", title: "LangGraph", body: "Parallel specialist agents + a critic that can send the team back to re-investigate.", control: "a stateful graph" },
  { tag: "V5", title: "A2A agents", body: "V4's specialists run as separate services and talk over the Agent2Agent protocol.", control: "a distributed graph" },
  { tag: "Router ★", title: "Final version", body: "Starts with V1+. Calls an LLM only when the evidence does not settle the case, and the full agent team only as a last step.", control: "evidence-based routing", hero: true },
];

export interface Step {
  n: string;
  title: string;
  detail: string;
  kind?: "gate" | "done";
}

export const pipeline: Step[] = [
  { n: "01", title: "Detect", detail: "Diagnose the root-cause service & fault." },
  { n: "02", title: "Authorize", detail: "Deterministic allow-list — not the LLM.", kind: "gate" },
  { n: "03", title: "Approve", detail: "Human-in-the-loop sign-off.", kind: "gate" },
  { n: "04", title: "Execute", detail: "Least-privilege, safe reversible restart." },
  { n: "05", title: "Verify", detail: "Confirm recovery from fresh metrics.", kind: "done" },
];

export interface Scenario {
  id: string;
  difficulty: "simple" | "moderate" | "hard";
  expected: string;
}

export const scenarios: Scenario[] = [
  { id: "order-error-spike", difficulty: "simple", expected: "order-service / error" },
  { id: "payment-latency-cascade", difficulty: "moderate", expected: "payment-service / latency" },
  { id: "payment-error-cascade", difficulty: "moderate", expected: "payment-service / error" },
  { id: "order-crash", difficulty: "moderate", expected: "order-service / crash" },
  { id: "multi-fault-order-masks-payment", difficulty: "hard", expected: "order-service / error" },
  { id: "payment-slow-degradation", difficulty: "hard", expected: "payment-service / latency" },
];

export interface Finding {
  title: string;
  body: string;
  tone: "warn" | "good";
}

export const findings: Finding[] = [
  { title: "More agents did not win", body: "The original multi-agent V4 got 30 of 54 right. One plain LLM call got 44. Free rules (V1+) got 49.", tone: "warn" },
  { title: "Agents need a way to say healthy", body: "V2 to V5 had to name a service, so all 17 healthy cases were scored wrong. In 9 of V4's 17, it wrote \"none\" as the service. In the other 8 it blamed a real one.", tone: "warn" },
  { title: "What fixed it", body: "V4e can answer healthy and gets an evidence summary computed by code. It got all 17 healthy cases right, and V4 went from 30 to 47 (p = 0.0015). If \"none\" counts as healthy, V4 scores 39 and the gain is not significant (p = 0.10). The final code check rejected no healthy case in this run.", tone: "good" },
  { title: "The honest limit", body: "The final version beat free rules by only 2 cases (51 vs 49, p = 0.63). That is not a significant difference. The cases are synthetic, and held-out was run once.", tone: "warn" },
];

export const topology = ["api-gateway", "order-service", "payment-service"];
export const faults = ["latency", "error", "cpu", "memory", "crash"];
export const tech = ["Python 3.12", "LiteLLM", "LangChain", "LangGraph", "A2A", "MCP", "FastAPI", "Prometheus", "Docker", "React", "pytest · mypy", "GitHub Actions"];
