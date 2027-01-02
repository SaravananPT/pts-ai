import { useState } from "react";
import Console from "./Console";
import Demo from "./Demo";
import {
  benchmarkSets,
  heldoutRows,
  archCards,
  pipeline,
  scenarios,
  findings,
  topology,
  faults,
  tech,
} from "./data";
import type { BenchmarkSet } from "./data";

const C = {
  bg: "var(--bg)",
  surface: "var(--surface)",
  surface2: "var(--surface-2)",
  ink: "var(--ink)",
  muted: "var(--muted)",
  border: "var(--border)",
  accent: "var(--accent)",
  good: "var(--good)",
  warn: "var(--warn)",
  crit: "var(--crit)",
};

function Bar({ pct, color }: { pct: number; color: string }) {
  return (
    <div
      className="flex-1 h-[7px] rounded-full overflow-hidden min-w-[60px]"
      style={{ background: C.surface2 }}
    >
      <div
        className="h-full rounded-full"
        style={{ width: `${Math.max(pct, 1)}%`, background: color }}
      />
    </div>
  );
}

function Pill({ value, tone }: { value: string; tone: "good" | "warn" }) {
  const color = tone === "good" ? C.good : C.warn;
  return (
    <span
      className="mono text-[11.5px] px-[9px] py-[2px] rounded-full border whitespace-nowrap"
      style={{ color, borderColor: color }}
    >
      {value}
    </span>
  );
}

function Section({
  id,
  title,
  note,
  children,
}: {
  id: string;
  title: string;
  note?: string;
  children: React.ReactNode;
}) {
  return (
    <section id={id} className="py-10 border-b" style={{ borderColor: C.border }}>
      <h2 className="text-[22px] font-semibold tracking-tight">{title}</h2>
      {note && (
        <p className="text-[13px] mt-1 mb-5" style={{ color: C.muted }}>
          {note}
        </p>
      )}
      {!note && <div className="mb-5" />}
      {children}
    </section>
  );
}

function StatusChip({ status }: { status: BenchmarkSet["status"] }) {
  const meta = {
    current: { label: "current", color: C.good },
    historical: { label: "earlier result", color: C.warn },
    pending: { label: "pending · not run", color: C.muted },
  }[status];
  return (
    <span
      className="mono text-[10.5px] px-2 py-[2px] rounded-full border uppercase tracking-wider"
      style={{ color: meta.color, borderColor: meta.color }}
    >
      {meta.label}
    </span>
  );
}

function BenchmarkTable({ set }: { set: BenchmarkSet }) {
  // Scale bars WITHIN this set only — never across sets, which are not comparable.
  const latencyMax = set.rows.length ? Math.max(...set.rows.map((a) => a.latencyMs), 1) : 1;
  const costMax = set.rows.length ? Math.max(...set.rows.map((a) => a.cost), 0) : 0;
  const dim = set.status !== "current";
  return (
    <div className="mb-6" style={{ opacity: dim ? 0.78 : 1 }}>
      <div className="flex items-center gap-2.5 mb-1.5 flex-wrap">
        <h3 className="text-[15px] font-semibold">{set.title}</h3>
        <StatusChip status={set.status} />
      </div>
      <p className="text-[12.5px] mb-3 max-w-[72ch]" style={{ color: C.muted }}>
        {set.caption}
      </p>
      {set.rows.length === 0 ? (
        <div
          className="rounded-[10px] border border-dashed px-4 py-6 text-[13px]"
          style={{ background: C.surface, borderColor: C.border, color: C.muted }}
        >
          No results yet — this run is gated on approval and no numbers are shown until it is
          measured.
        </div>
      ) : (
        <div
          className="overflow-x-auto rounded-[10px] border"
          style={{ background: C.surface, borderColor: C.border }}
        >
          <table className="w-full border-collapse min-w-[640px]">
            <thead>
              <tr>
                {["Architecture", "Accuracy", "Mean latency", "Cost"].map((h) => (
                  <th
                    key={h}
                    className="text-left px-3.5 py-3 mono text-[11px] tracking-wider uppercase font-semibold border-b"
                    style={{ color: C.muted, borderColor: C.border }}
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {set.rows.map((a) => (
                <tr
                  key={a.id}
                  style={{
                    background: a.router
                      ? "color-mix(in srgb, var(--accent) 8%, transparent)"
                      : "transparent",
                  }}
                >
                  <td className="px-3.5 py-3 border-b" style={{ borderColor: C.border }}>
                    <div className="font-semibold text-[13.5px]">
                      {a.router ? "★ " : ""}
                      {a.name}
                    </div>
                    <div className="mono text-[11.5px]" style={{ color: C.muted }}>
                      {a.sub}
                    </div>
                  </td>
                  <td className="px-3.5 py-3 border-b" style={{ borderColor: C.border }}>
                    <div className="flex items-center gap-2.5">
                      <Pill value={`${a.accuracy}%`} tone={a.accuracy === 100 ? "good" : "warn"} />
                      <Bar pct={a.accuracy} color={a.accuracy === 100 ? C.good : C.warn} />
                    </div>
                  </td>
                  <td className="px-3.5 py-3 border-b" style={{ borderColor: C.border }}>
                    <div className="flex items-center gap-2.5">
                      <span className="mono text-[13px] min-w-[64px]">{a.latencyMs} ms</span>
                      <Bar pct={(a.latencyMs / latencyMax) * 100} color={C.accent} />
                    </div>
                  </td>
                  <td className="px-3.5 py-3 border-b" style={{ borderColor: C.border }}>
                    <div className="flex items-center gap-2.5">
                      <span className="mono text-[13px] min-w-[64px]">${a.cost.toFixed(4)}</span>
                      <Bar pct={costMax ? (a.cost / costMax) * 100 : 0} color={C.accent} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function HeldoutTable() {
  const [all, setAll] = useState(false);
  const rows = all ? heldoutRows : heldoutRows.filter((r) => r.main);
  return (
    <>
    <div
      className="overflow-x-auto rounded-[10px] border mb-3"
      style={{ background: C.surface, borderColor: C.border }}
    >
      <table className="w-full border-collapse min-w-[720px]">
        <thead>
          <tr>
            {["Version", "Correct", "95% CI", "Healthy missed", "AI calls", "Cost / incident"].map((h) => (
              <th
                key={h}
                className="text-left px-3.5 py-3 mono text-[11px] tracking-wider uppercase font-semibold border-b"
                style={{ color: C.muted, borderColor: C.border }}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const pct = (r.correct / r.cases) * 100;
            const cell = "px-3.5 py-2.5 border-b mono text-[13px] whitespace-nowrap";
            return (
              <tr
                key={r.id}
                style={{
                  background: r.router
                    ? "color-mix(in srgb, var(--accent) 8%, transparent)"
                    : "transparent",
                }}
              >
                <td className="px-3.5 py-2.5 border-b" style={{ borderColor: C.border }}>
                  <div className="font-semibold text-[13.5px]">
                    {r.router ? "★ " : ""}
                    {r.name}
                  </div>
                  <div className="mono text-[11.5px]" style={{ color: C.muted }}>
                    {r.sub}
                  </div>
                </td>
                <td className={cell} style={{ borderColor: C.border }}>
                  <div className="flex items-center gap-2.5">
                    <span className="min-w-[104px]">
                      {pct.toFixed(1)}% ({r.correct}/{r.cases})
                    </span>
                    <Bar pct={pct} color={r.router ? C.accent : C.muted} />
                  </div>
                </td>
                <td className={cell} style={{ borderColor: C.border, color: C.muted }}>
                  {r.ciLow}–{r.ciHigh}
                </td>
                <td
                  className={cell}
                  style={{ borderColor: C.border, color: r.falseAlarms ? C.crit : C.good }}
                >
                  {r.falseAlarms} / {r.healthyCases}
                </td>
                <td className={cell} style={{ borderColor: C.border }}>
                  {r.llmCalls.toFixed(2)}
                </td>
                <td className={cell} style={{ borderColor: C.border }}>
                  ${r.costPerCase.toFixed(4)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
      <button
        onClick={() => setAll(!all)}
        aria-expanded={all}
        className="mb-4 text-[13px] px-3 py-1.5 rounded-[8px] border cursor-pointer"
        style={{ background: C.surface2, color: C.ink, borderColor: C.border }}
      >
        {all ? "Show the main 6" : `Show all ${heldoutRows.length} versions`}
      </button>
    </>
  );
}

// The console needs the FastAPI backend, which only runs locally. A public build
// opens on the results and does not offer a console that cannot connect.
const isLocal = ["localhost", "127.0.0.1"].includes(location.hostname);

export default function App() {
  const [theme, setTheme] = useState<"light" | "dark" | null>(null);
  const [view, setView] = useState<"console" | "report">(
    !isLocal || location.hash === "#report" ? "report" : "console",
  );
  const show = (v: "console" | "report") => {
    history.replaceState(null, "", v === "report" ? "#report" : "#console");
    setView(v);
  };

  const toggle = () => {
    const root = document.documentElement;
    const cur =
      theme ??
      (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    const next = cur === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    setTheme(next);
  };

  return (
    <div className="min-h-screen" style={{ background: C.bg, color: C.ink }}>
      {/* header */}
      <header
        className="sticky top-0 z-10 border-b backdrop-blur"
        style={{
          borderColor: C.border,
          background: "color-mix(in srgb, var(--surface) 86%, transparent)",
        }}
      >
        <div className="max-w-[1080px] mx-auto px-5 flex flex-wrap items-center gap-3.5 py-3">
          <div className="flex items-baseline gap-2.5">
            <b className="text-[18px] tracking-wide">PTS&nbsp;AI</b>
            <span
              className="mono text-[12px] px-2 py-[2px] rounded-full border"
              style={{ color: C.accent, borderColor: C.border }}
            >
              OpsPilot
            </span>
          </div>
          <span className="text-[13px] hidden sm:inline" style={{ color: C.muted }}>
            Platform Troubleshooting &amp; Stability · Detect · Investigate · Resolve
          </span>
          <span className="flex-1" />
          {isLocal && (
          <nav className="flex gap-1" aria-label="views">
            {(["console", "report"] as const).map((v) => (
              <button
                key={v}
                onClick={() => show(v)}
                aria-current={view === v ? "page" : undefined}
                className="mono text-[12px] px-3 py-1.5 rounded-full border cursor-pointer"
                style={{
                  background: view === v ? C.accent : C.surface2,
                  color: view === v ? "var(--surface)" : C.ink,
                  borderColor: C.border,
                }}
              >
                {v === "console" ? "console (live API)" : "results"}
              </button>
            ))}
          </nav>
          )}
          <a
            href="https://github.com/SaravananPT/pts-ai"
            className="mono text-[12px] px-3 py-1.5"
            style={{ color: C.accent }}
          >
            GitHub
          </a>
          <button
            onClick={toggle}
            className="mono text-[12px] px-3 py-1.5 rounded-full border cursor-pointer"
            style={{ background: C.surface2, color: C.ink, borderColor: C.border }}
          >
            ◐ theme
          </button>
        </div>
      </header>

      {view === "console" ? (
        <main className="max-w-[1080px] mx-auto px-5">
          <Console />
        </main>
      ) : (
      <main className="max-w-[1080px] mx-auto px-5">
        {/* verdict */}
        <section className="py-10 border-b" style={{ borderColor: C.border }}>
          <p
            className="mono text-[11px] tracking-[0.14em] uppercase"
            style={{ color: C.muted }}
          >
            AI incident response for DevOps
          </p>
          <h1 className="text-[clamp(26px,4vw,40px)] leading-[1.12] font-bold mt-3 text-balance">
            Find what broke.{" "}
            <span style={{ color: C.accent }}>Fix it safely, with approval.</span>
          </h1>
          <p className="text-[15px] mt-3.5 max-w-[64ch]" style={{ color: C.muted }}>
            When a service fails, OpsPilot reads the metrics and logs across connected services, names
            the root cause with its evidence, and proposes a service restart. A person approves it,
            and the system checks that the service recovered.
          </p>
          <a
            href="#try"
            onClick={(e) => {
              e.preventDefault();
              document.getElementById("try")?.scrollIntoView({ behavior: "smooth" });
            }}
            className="inline-block mt-5 text-[14px] font-semibold px-4 py-2 rounded-[8px]"
            style={{ background: C.accent, color: "var(--surface)" }}
          >
            Try an incident
          </a>
        </section>

        <Section
          id="try"
          title="Try an incident"
          note="Pick an incident and watch the investigation. These are recorded answers from the held-out benchmark, hand-picked to show different paths. Nothing runs live on this page."
        >
          <Demo />
        </Section>

        {/* resolution */}
        <Section
          id="loop"
          title="From alert to recovery"
          note="The LLM only proposes. Authorization is deterministic and outside the model; a human approves; execution is least-privilege; recovery is verified from fresh telemetry."
        >
          <div className="flex flex-wrap gap-2">
            {pipeline.map((s) => (
              <div
                key={s.n}
                className="flex-1 min-w-[130px] rounded-[10px] border p-3.5"
                style={{
                  background: C.surface,
                  borderColor:
                    s.kind === "gate"
                      ? "color-mix(in srgb, var(--warn) 45%, var(--border))"
                      : s.kind === "done"
                        ? "color-mix(in srgb, var(--good) 45%, var(--border))"
                        : C.border,
                }}
              >
                <div className="mono text-[11px]" style={{ color: C.accent }}>
                  {s.n}
                </div>
                <div className="font-semibold text-[14px] my-0.5">{s.title}</div>
                <div className="text-[12px]" style={{ color: C.muted }}>
                  {s.detail}
                </div>
              </div>
            ))}
          </div>
          <figure className="m-0 mt-4">
            <img
              src="./approved-fix.png"
              alt="Operator console: a restart of payment-service, proposed by the operator, approved by a different person, executed, and verified as recovered"
              width={1080}
              height={385}
              loading="lazy"
              className="w-full h-auto rounded-[10px] border"
              style={{ borderColor: C.border }}
            />
            <figcaption className="text-[12.5px] mt-2" style={{ color: C.muted }}>
              A real run on my local simulation (14 Dec 2026): payment-service was broken on purpose,
              the restart was approved, and recovery was confirmed from new traffic.
            </figcaption>
          </figure>
        </Section>

        {/* topology */}
        <Section
          id="topo"
          title="The environment it investigates"
          note="A breakable microservice chain with runtime fault injection, emitting real logs, Prometheus metrics, and trace-ids."
        >
          <div className="flex items-center gap-2.5 flex-wrap mono text-[13px]">
            {topology.map((s, i) => (
              <span key={s} className="flex items-center gap-2.5">
                <span
                  className="rounded-[10px] border px-3.5 py-2.5"
                  style={{ background: C.surface, borderColor: C.border }}
                >
                  {s}
                </span>
                {i < topology.length - 1 && (
                  <span style={{ color: C.accent }} className="font-bold">
                    →
                  </span>
                )}
              </span>
            ))}
            <span className="flex-1" />
            {faults.map((f) => (
              <span
                key={f}
                className="mono text-[11.5px] rounded-full border px-2.5 py-1"
                style={{ background: C.surface2, borderColor: C.border, color: C.muted }}
              >
                {f}
              </span>
            ))}
          </div>
        </Section>

        {/* scenarios */}
        <Section
          id="scenarios"
          title="Failures you can inject"
          note="Each scenario breaks a service on purpose. The real cause is known, so every answer can be checked."
        >
          <div className="grid gap-2.5 grid-cols-[repeat(auto-fit,minmax(240px,1fr))]">
            {scenarios.map((s) => {
              const tone =
                s.difficulty === "hard" ? C.crit : s.difficulty === "moderate" ? C.warn : C.good;
              return (
                <div
                  key={s.id}
                  className="rounded-[10px] border p-3.5 flex flex-col gap-1.5"
                  style={{ background: C.surface, borderColor: C.border }}
                >
                  <div className="flex items-center gap-2">
                    <span
                      className="mono text-[10.5px] px-2 py-[2px] rounded-full border uppercase"
                      style={{ color: tone, borderColor: tone }}
                    >
                      {s.difficulty}
                    </span>
                    <span className="mono text-[12.5px]">{s.id}</span>
                  </div>
                  <span className="text-[12.5px]" style={{ color: C.muted }}>
                    expected → <span className="mono">{s.expected}</span>
                  </span>
                </div>
              );
            })}
          </div>
        </Section>

        {/* architectures */}
        <Section
          id="arch"
          title="The building blocks I tested"
          note="Each takes an incident and returns a diagnosis, so the comparison is fair. What differs is who decides the steps."
        >
          <div className="grid gap-3.5 grid-cols-[repeat(auto-fit,minmax(200px,1fr))]">
            {archCards.map((c) => (
              <div
                key={c.tag}
                className="rounded-[10px] border p-4 flex flex-col gap-2"
                style={{
                  background: C.surface,
                  borderColor: c.hero
                    ? "color-mix(in srgb, var(--accent) 50%, var(--border))"
                    : C.border,
                  boxShadow: c.hero
                    ? "0 0 0 1px color-mix(in srgb, var(--accent) 20%, transparent)"
                    : "none",
                }}
              >
                <span className="mono text-[10.5px] tracking-wider uppercase" style={{ color: C.accent }}>
                  {c.tag}
                </span>
                <h3 className="text-[15px] font-semibold">{c.title}</h3>
                <p className="text-[13px] m-0" style={{ color: C.muted }}>
                  {c.body}
                </p>
                <span
                  className="mono text-[11.5px] pt-2 mt-auto border-t border-dashed"
                  style={{ borderColor: C.border }}
                >
                  control: {c.control}
                </span>
              </div>
            ))}
          </div>
        </Section>

        {/* benchmark — three separate datasets, never merged (incomparable) */}
        <Section
          id="bench"
          title="Proof: how well does it work?"
          note="All problems are synthetic. Each set was locked before any AI saw it, and each design ran once on Gemini Flash-Lite."
        >
          <div
            className="rounded-[10px] border p-[18px] mb-5 max-w-[76ch]"
            style={{
              background: C.surface,
              borderColor: "color-mix(in srgb, var(--accent) 45%, var(--border))",
            }}
          >
            <div className="text-[13.5px] font-semibold mb-3">
              Latest test: 200 new, deliberately hard problems
            </div>
            <div className="grid grid-cols-3 gap-3.5">
              {[
                { k: "179", l: "final version: rules and AI together", accent: true },
                { k: "162", l: "one plain AI call" },
                { k: "132", l: "free rules, no AI" },
              ].map((t) => (
                <div key={t.l}>
                  <div
                    className="mono text-[clamp(24px,3.4vw,34px)] font-semibold"
                    style={{ color: t.accent ? C.accent : C.ink }}
                  >
                    {t.k}
                  </div>
                  <div className="text-[12.5px] mt-1" style={{ color: C.muted }}>
                    {t.l}
                  </div>
                </div>
              ))}
            </div>
            <p className="text-[12.5px] mt-3" style={{ color: C.muted }}>
              Correct out of 200 on the first attempt. A clear win over rules (p &lt; 0.0001) and over
              plain AI (p = 0.0002), with no mistakes on the 30 healthy systems. I wrote one half (94 of
              100 right); another AI that never saw the app wrote the failures in the other half (85 of
              100). All are synthetic and over-represent what rules are bad at, so this does not mean AI
              wins on every incident.
            </p>
          </div>
          <h3 className="text-[15px] font-semibold mb-3">First test: 54 cases (37 incidents, 17 healthy), older router</h3>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3.5 mb-5">
            {[
              { k: "51 / 54", l: "correct with the final version · agent team alone (V4): 30", accent: true },
              { k: "0 / 17", l: "healthy systems marked wrong · V4: 17 (9 of them said 'none')" },
              { k: "1.06", l: "AI calls per case · V4: 4.19" },
            ].map((t) => (
              <div
                key={t.l}
                className="rounded-[10px] border p-[18px]"
                style={{
                  background: C.surface,
                  borderColor: t.accent
                    ? "color-mix(in srgb, var(--accent) 45%, var(--border))"
                    : C.border,
                }}
              >
                <div
                  className="mono text-[clamp(24px,3.4vw,34px)] font-semibold"
                  style={{ color: t.accent ? C.accent : C.ink }}
                >
                  {t.k}
                </div>
                <div className="text-[12.5px] mt-1" style={{ color: C.muted }}>
                  {t.l}
                </div>
              </div>
            ))}
          </div>
          <p
            className="text-[13.5px] mb-5 max-w-[76ch] rounded-[10px] border p-[15px]"
            style={{ background: C.surface, borderColor: C.border }}
          >
            <b>Then I made the test harder.</b> On 150 new cases the final version got 126 right
            (84%) and free rules got 123 (82%), again too close to call. Neither was wrong on any of
            the 45 healthy systems. It named the right service in 100 of 105 incidents; most misses
            called a CPU or memory problem &ldquo;latency&rdquo;.
          </p>
          <p
            className="text-[13.5px] mb-5 max-w-[76ch] rounded-[10px] border p-[15px]"
            style={{ background: C.surface, borderColor: C.border }}
          >
            <b>Then I fixed what was wrong.</b> A first set of 100 hard cases showed my router
            trusting the rules too often: it got 69, one plain AI call got 87. Now it asks the AI
            whenever the logs say something the rules do not know. The result at the top of this
            section is on 200 other cases, locked before any AI saw them.
          </p>
          <HeldoutTable />
          <p className="text-[12.5px] mb-8 max-w-[76ch]" style={{ color: C.muted }}>
            A failed call counts as a wrong answer. Cost is the list price; the runs used the free
            tier. Overlapping intervals are not proof of a difference: the final version (51) and
            free rules (49) are statistically indistinguishable here. V2 to V5 and the old routers had
            no way to answer &ldquo;healthy&rdquo;. V4 wrote &ldquo;none&rdquo; in 9 of its 17 misses and
            V5 in 7; counting those as healthy, they score 39 and 38.
          </p>
          <h3 className="text-[15px] font-semibold mb-3">Earlier benchmarks</h3>
          {benchmarkSets.map((set) => (
            <BenchmarkTable key={set.id} set={set} />
          ))}
        </Section>

        {/* findings */}
        <Section id="find" title="What I learned">
          <div className="grid gap-3.5 grid-cols-[repeat(auto-fit,minmax(240px,1fr))]">
            {findings.map((f) => (
              <div
                key={f.title}
                className="rounded-[10px] border p-[15px]"
                style={{
                  background: C.surface,
                  borderColor: C.border,
                  borderLeft: `3px solid ${f.tone === "warn" ? C.warn : C.good}`,
                }}
              >
                <h3 className="text-[14px] font-semibold mb-1.5">{f.title}</h3>
                <p className="text-[12.5px] m-0" style={{ color: C.muted }}>
                  {f.body}
                </p>
              </div>
            ))}
          </div>
        </Section>

        {/* footer */}
        <footer className="py-8 text-[13px]" style={{ color: C.muted }}>
          <div className="flex flex-wrap gap-2 mb-3.5">
            {tech.map((t) => (
              <span
                key={t}
                className="mono text-[11.5px] rounded-full border px-2.5 py-1"
                style={{ background: C.surface2, borderColor: C.border }}
              >
                {t}
              </span>
            ))}
          </div>
          PTS AI — OpsPilot · adaptive multi-agent AIOps · every metric reproducible ·{" "}
          <a href="https://github.com/SaravananPT/pts-ai" style={{ color: C.accent }}>
            github.com/SaravananPT/pts-ai
          </a>
        </footer>
      </main>
      )}
    </div>
  );
}
