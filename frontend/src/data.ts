// Benchmark results are kept in THREE SEPARATE datasets that must never be
// merged into one table (P12-6): they measure different architectures, on
// different data, under different conditions, and are NOT comparable.
//
//   1. historicalLive — pre-Phase-9 run on 3 live-Gemini scenarios. SUPERSEDED:
//      the LLM rows (V2–V4, router) predate the answer-leakage fix (P1-9) and are
//      pending re-measurement. Kept for history only.
//   2. offlineFixture — the CURRENT authoritative run on the 100-case offline
//      DevOps fixture catalog (deterministic, ground-truth by construction, $0 —
//      no LLM). Machine-generated from benchmarks/report.json (P11-13) so the
//      dashboard numbers track the measured report exactly.
//   3. futureLive — the GATED live-Gemini run over the fixture catalog. Not yet
//      run (needs budget approval); intentionally empty — no fabricated numbers.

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
    title: "Current benchmark — offline DevOps fixtures",
    caption:
      "100 realistic DevOps incident fixtures (deterministic, ground-truth by construction, $0 — no LLM yet). Generated from benchmarks/report.json; offline latency is sub-millisecond. V1+ aces the catalog because its ground truth is a log signature a rule engine can match — which is exactly why LLM value needs the live run below.",
    status: "current",
    rows: offlineFixtureRows,
  },
  {
    id: "historical-live",
    title: "Historical benchmark — 3 live-Gemini scenarios (superseded)",
    caption:
      "Pre-Phase-9 run on 3 hand-authored scenarios. The LLM rows (V2–V4, router) predate the answer-leakage fix and are pending re-measurement. Kept for history and NOT comparable to the offline set above — different data, different metric, different conditions.",
    status: "historical",
    rows: historicalLive,
  },
  {
    id: "future-live",
    title: "Planned benchmark — live Gemini over the fixture catalog",
    caption:
      "A stratified live-LLM run (V1, V1+, V2, V3, V4, both routers on the SAME subset) is gated on approval of the Gemini free-tier budget and has not been run. Numbers are withheld rather than fabricated.",
    status: "pending",
    rows: [],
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
  { title: "V1 breaks on soft degradation", body: "When a service is slow but under the timeout there's no failure trail — V1 blamed the entry service. That's where LLM reasoning earns its cost.", tone: "warn" },
  { title: "More agents ≠ better", body: "V4 (parallel + critic) was the slowest and added zero accuracy on these incidents — and cost no less than the single-agent V2. Complexity must be earned, not assumed.", tone: "warn" },
  { title: "Provider-independent", body: "LiteLLM behind one abstraction; swapping model/provider is a one-line config change — proven when a model id 404'd.", tone: "good" },
  { title: "Safe by construction", body: "The LLM only proposes. A deterministic allow-list authorizes, a human approves — injected/hallucinated actions never execute.", tone: "good" },
];

export const topology = ["api-gateway", "order-service", "payment-service"];
export const faults = ["latency", "error", "cpu", "memory", "crash"];
export const tech = ["Python 3.12", "LiteLLM", "LangChain", "LangGraph", "FastAPI", "Prometheus", "Docker", "pytest · mypy", "GitHub Actions"];
