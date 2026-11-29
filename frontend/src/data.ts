// Measured data from the OpsPilot benchmark (docs/EVALUATION.md),
// 3-scenario apples-to-apples comparison.
//
// NOTE: `benchmark.generated.ts` is produced from benchmarks/report.json by
// `make frontend-data` — prefer importing that once a post-Phase-9 report is
// generated. The LLM accuracy figures below (V2/V3/V4/router) predate the Phase 9
// answer-leakage fix (P1-9) and are pending re-measurement; latency/cost and V1
// are unaffected. See the Phase 9 note in docs/EVALUATION.md.

import { benchmark as measured } from "./benchmark.generated";

export interface ArchRow {
  id: string;
  name: string;
  sub: string;
  accuracy: number; // %
  latencyMs: number;
  cost: number; // USD, total across scenarios
  router?: boolean;
}

// Curated rows. The LLM rows (v2/v3/v4/router) predate the Phase 9 leakage fix
// and are pending re-measurement (see docs/EVALUATION.md). The deterministic
// rows are authoritatively replaced by the machine-generated `measured` data
// (P11-13) so the dashboard numbers track benchmarks/report.json exactly.
const curated: ArchRow[] = [
  { id: "v1", name: "V1 · Deterministic", sub: "no LLM · graph-walk RCA", accuracy: 67, latencyMs: 66, cost: 0 },
  { id: "v2", name: "V2 · Single agent", sub: "LangChain · tool loop", accuracy: 100, latencyMs: 3462, cost: 0.0051 },
  { id: "v3", name: "V3 · Sequential", sub: "fixed specialist pipeline", accuracy: 100, latencyMs: 2375, cost: 0.0025 },
  { id: "v4", name: "V4 · LangGraph", sub: "parallel + critic", accuracy: 100, latencyMs: 3861, cost: 0.0047 },
  { id: "router", name: "Adaptive router", sub: "V1 → escalate when unsure", accuracy: 100, latencyMs: 1225, cost: 0.0016, router: true },
];

// Generated (real, measured) rows override curated ones by id; any new generated
// architectures are appended. This is the single source the dashboard renders.
const _byId = new Map<string, ArchRow>(curated.map((r) => [r.id, r]));
for (const r of measured) _byId.set(r.id, r);
export const architectures: ArchRow[] = Array.from(_byId.values());

export interface ArchCard {
  tag: string;
  title: string;
  body: string;
  control: string;
  hero?: boolean;
}

export const archCards: ArchCard[] = [
  { tag: "V1", title: "Deterministic", body: "Hand-coded graph walk over metrics. Fast, free, exact — but only for incidents someone predicted.", control: "plain Python" },
  { tag: "V2", title: "Single agent", body: "One LLM loops over tools, choosing what to check and when to stop.", control: "the LLM (dynamic)" },
  { tag: "V3", title: "Sequential", body: "A fixed assembly line of specialist steps, each with one narrow job.", control: "the pipeline (fixed)" },
  { tag: "V4", title: "LangGraph", body: "Parallel specialist agents + a critic that can send the team back to re-investigate.", control: "a stateful graph" },
  { tag: "Router ★", title: "Adaptive", body: "Runs V1 first; escalates to an LLM only when confidence is low. Best cost/accuracy.", control: "cost-aware routing", hero: true },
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
  { n: "04", title: "Execute", detail: "Least-privilege, idempotent restart." },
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
  { title: "V1 breaks on soft degradation", body: "When a service is slow but under the timeout there's no failure trail — V1 blamed the entry service. That's where LLM reasoning earns its cost.", tone: "warn" },
  { title: "More agents ≠ better", body: "V4 (parallel + critic) was the most expensive and added zero accuracy on these incidents. Complexity must be earned, not assumed.", tone: "warn" },
  { title: "Provider-independent", body: "LiteLLM behind one abstraction; swapping model/provider is a one-line config change — proven when a model id 404'd.", tone: "good" },
  { title: "Safe by construction", body: "The LLM only proposes. A deterministic allow-list authorizes, a human approves — injected/hallucinated actions never execute.", tone: "good" },
];

export const topology = ["api-gateway", "order-service", "payment-service"];
export const faults = ["latency", "error", "cpu", "memory", "crash"];
export const tech = ["Python 3.12", "LiteLLM", "LangChain", "LangGraph", "FastAPI", "Prometheus", "Docker", "pytest · mypy", "GitHub Actions"];
