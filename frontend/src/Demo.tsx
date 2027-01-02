import { useEffect, useState } from "react";
import { demoCases } from "./demo.generated";

export interface DemoCase {
  id: string;
  title: string;
  why: string;
  symptom: string;
  services: {
    name: string;
    reachable: boolean;
    errorPct: number | null;
    latencyMs: number;
    logs: string[];
  }[];
  solver: string;
  route: string;
  answer: string;
  confidence: number | null;
  rationale: string;
  cited: string[];
  nextStep: string | null;
  expected: string;
  expectedAlso: string[];
  correct: boolean;
  llmCalls: number;
  latencyS: number;
  costUsd: number;
  v4Answer: string;
  v4Correct: boolean;
}

const SOLVER: Record<string, string> = {
  deterministic_healthy: "Free health check settled it. No LLM was called.",
  v1_log_rules: "Free rules found it and the evidence check agreed. No LLM was called.",
  llm_single: "The rules were not sure, so it asked an LLM once.",
  v4e_evidence_gated: "The evidence was unclear, so it used the full agent team.",
};

const LAST_STEP = 3;
const card = { background: "var(--surface)", borderColor: "var(--border)" };
const muted = { color: "var(--muted)" };

function v4Verdict(c: DemoCase) {
  if (c.v4Correct) return "correct";
  if (c.expected === "healthy") return "false alarm";
  return c.expectedAlso.includes(c.v4Answer) ? "found only the second failure" : "wrong";
}

function report(c: DemoCase) {
  return [
    `# Incident report: ${c.title}`,
    `Case ${c.id} (synthetic, recorded benchmark result)`,
    "",
    `**Reported:** ${c.symptom}`,
    `**Root cause:** ${c.answer === "healthy" ? "No incident. The system is healthy." : c.answer}`,
    `**Why:** ${c.rationale}`,
    c.cited.length ? `**Evidence:** ${c.cited.join(", ")}` : "",
    c.nextStep ? `**Suggested next step:** ${c.nextStep}` : "",
    `**Cost:** ${c.llmCalls} LLM calls, $${c.costUsd.toFixed(5)}`,
  ]
    .filter((l, i) => l || i === 2)
    .join("\n");
}

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-[10px] border p-4" style={card}>
      <h3 className="text-[14px] font-semibold mb-2">
        <span className="mono mr-2" style={{ color: "var(--accent)" }}>
          {n}
        </span>
        {title}
      </h3>
      {children}
    </div>
  );
}

export default function Demo() {
  const [id, setId] = useState(demoCases[0].id);
  const [step, setStep] = useState(0); // 0 = not started
  const [copied, setCopied] = useState(false);
  const c = demoCases.find((x) => x.id === id) ?? demoCases[0];

  useEffect(() => {
    if (step === 0 || step >= LAST_STEP) return;
    const t = setTimeout(() => setStep(step + 1), 900);
    return () => clearTimeout(t);
  }, [step]);

  const pick = (next: string) => {
    setId(next);
    setStep(0);
    setCopied(false);
  };
  const copy = async () => {
    await navigator.clipboard.writeText(report(c));
    setCopied(true);
  };

  return (
    <div className="grid gap-3.5">
      <div className="grid gap-2 grid-cols-[repeat(auto-fit,minmax(300px,1fr))]">
        {demoCases.map((x) => (
          <button
            key={x.id}
            onClick={() => pick(x.id)}
            aria-pressed={x.id === id}
            className="text-left rounded-[10px] border p-3 cursor-pointer"
            style={{
              background: "var(--surface)",
              color: "var(--ink)",
              borderColor: x.id === id ? "var(--accent)" : "var(--border)",
              boxShadow: x.id === id ? "0 0 0 1px var(--accent)" : "none",
            }}
          >
            <span className="block text-[13.5px] font-semibold">{x.title}</span>
            <span className="block text-[12px] mt-0.5" style={muted}>
              {x.why}
            </span>
          </button>
        ))}
      </div>

      <div className="rounded-[10px] border p-4" style={card}>
        <p className="text-[13.5px] mb-3">
          <b>Alert:</b> {c.symptom}
        </p>
        <div className="grid gap-2.5 grid-cols-[repeat(auto-fit,minmax(240px,1fr))]">
          {c.services.map((s) => {
            const bad = !s.reachable || (s.errorPct ?? 0) >= 5 || s.latencyMs >= 1000;
            return (
              <div
                key={s.name}
                className="rounded-[8px] border p-3 min-w-0"
                style={{ borderColor: bad ? "var(--warn)" : "var(--good)" }}
              >
                <div className="text-[13px] font-semibold">{s.name}</div>
                <div className="mono text-[11.5px] mb-1.5" style={{ color: bad ? "var(--warn)" : "var(--good)" }}>
                  {s.reachable ? `${s.errorPct ?? "–"}% errors · ${s.latencyMs} ms` : "unreachable"}
                </div>
                <ul className="mono text-[11px] m-0 p-0 list-none break-words" style={muted}>
                  {s.logs.map((l, i) => (
                    <li key={i}>{l}</li>
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
        <button
          onClick={() => setStep(1)}
          disabled={step > 0 && step < LAST_STEP}
          className="mt-4 text-[14px] font-semibold px-4 py-2 rounded-[8px] border cursor-pointer"
          style={{ background: "var(--accent)", color: "var(--surface)", borderColor: "var(--accent)" }}
        >
          {step === 0 ? "Investigate" : step < LAST_STEP ? "Investigating…" : "Replay"}
        </button>
      </div>

      <div className="grid gap-3.5" aria-live="polite">
        {step >= 1 && (
          <Step n={1} title="Choose the cheapest way to solve it">
            <p className="text-[13px]">{SOLVER[c.solver] ?? c.solver}</p>
            <p className="mono text-[11.5px] mt-1 break-words" style={muted}>
              {c.route}
            </p>
          </Step>
        )}
        {step >= 2 && (
          <Step n={2} title="Name the root cause and show the evidence">
            <p className="text-[16px] font-semibold">
              {c.answer === "healthy" ? "No incident. The system is healthy." : c.answer}
              {c.confidence !== null && (
                <span className="mono text-[12px] font-normal ml-2" style={muted}>
                  score {c.confidence.toFixed(2)} (not a probability)
                </span>
              )}
            </p>
            <p className="text-[13px] mt-1" style={muted}>
              {c.rationale}
            </p>
            {c.cited.length > 0 && (
              <p className="mono text-[11.5px] mt-2 break-words" style={{ color: "var(--accent)" }}>
                {c.cited.join("  ·  ")}
              </p>
            )}
            {c.nextStep && (
              <p className="text-[13px] mt-2">
                <b>Suggested next step:</b> {c.nextStep}
              </p>
            )}
            {c.answer !== "healthy" && (
            <p className="text-[12px] mt-2" style={muted}>
              In the full app, a restart runs only after a second person approves it, and recovery is
              then checked.
            </p>
            )}
          </Step>
        )}
        {step >= 3 && (
          <Step n={3} title="Check it against the real answer">
            <p className="text-[13.5px]">
              <b style={{ color: c.correct ? "var(--good)" : "var(--crit)" }}>
                {c.correct ? "Correct." : "Wrong."}
              </b>{" "}
              Real answer: {c.expected}
              {c.expectedAlso.length > 0 && (
                <>. There was also a second failure it did not name: {c.expectedAlso.join(", ")}</>
              )}
            </p>
            <p className="text-[13px] mt-1" style={muted}>
              Original multi-agent V4 answered: {c.v4Answer} ({v4Verdict(c)})
            </p>
            <div className="flex flex-wrap items-center gap-3 mt-3">
              <span className="mono text-[12px]">
                {c.llmCalls} LLM {c.llmCalls === 1 ? "call" : "calls"} · {c.latencyS < 0.1 ? "under 0.1" : c.latencyS} s · ${c.costUsd.toFixed(4)}
              </span>
              <button
                onClick={copy}
                className="text-[12.5px] px-3 py-1.5 rounded-[8px] border cursor-pointer"
                style={{ background: "var(--surface-2)", color: "var(--ink)", borderColor: "var(--border)" }}
              >
                {copied ? "Copied" : "Copy incident report"}
              </button>
            </div>
          </Step>
        )}
      </div>
    </div>
  );
}
