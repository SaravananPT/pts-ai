// OpsPilot operations console (Phase 15). Every value shown comes from a live
// API response; nothing here is hardcoded result data.
import { useCallback, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  api, describeError, getKey, setKey, API_BASE,
} from "./api";
import type {
  ArchInfo, AuditEvent, Benchmarks, Diagnosis, DiagnoseBody, Fixture, HistoryRow,
  Proposal, Role, ServiceHealth, Topology,
} from "./api";

const C = {
  surface: "var(--surface)", surface2: "var(--surface-2)", ink: "var(--ink)",
  muted: "var(--muted)", border: "var(--border)", accent: "var(--accent)",
  good: "var(--good)", warn: "var(--warn)", crit: "var(--crit)",
};

// ---------------------------------------------------------------- primitives
function Panel({ title, note, right, children }: {
  title: string; note?: string; right?: ReactNode; children: ReactNode;
}) {
  return (
    <section className="rounded-[10px] border p-4" style={{ background: C.surface, borderColor: C.border }}>
      <div className="flex items-baseline gap-3 mb-3">
        <h3 className="text-[15px] font-semibold m-0">{title}</h3>
        {note && <span className="text-[12px]" style={{ color: C.muted }}>{note}</span>}
        <span className="flex-1" />
        {right}
      </div>
      {children}
    </section>
  );
}

function Btn({ children, onClick, disabled, tone = "accent" }: {
  children: ReactNode; onClick: () => void; disabled?: boolean; tone?: "accent" | "good" | "crit" | "warn" | "plain";
}) {
  const color = tone === "plain" ? C.ink : tone === "accent" ? C.accent : C[tone];
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className="mono text-[12px] px-3 py-1.5 rounded-md border cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
      style={{ color, borderColor: color, background: C.surface2 }}
    >
      {children}
    </button>
  );
}

function Chip({ children, tone }: { children: ReactNode; tone?: "good" | "warn" | "crit" | "accent" }) {
  const color = tone ? C[tone] : C.muted;
  return (
    <span className="mono text-[11px] px-2 py-[1px] rounded-full border whitespace-nowrap"
      style={{ color, borderColor: color }}>
      {children}
    </span>
  );
}

function Err({ msg }: { msg: string | null }) {
  if (!msg) return null;
  return <p className="mono text-[12px] mt-2" style={{ color: C.crit }} role="alert">{msg}</p>;
}

function Kv({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="rounded-md border px-3 py-2" style={{ borderColor: C.border, background: C.surface2 }}>
      <div className="text-[11px]" style={{ color: C.muted }}>{k}</div>
      <div className="mono text-[14px]">{v}</div>
    </div>
  );
}

const fmtPct = (x: unknown) => (typeof x === "number" ? `${(x * 100).toFixed(1)}%` : "—");
const fmtNum = (x: unknown, d = 2) => (typeof x === "number" ? x.toFixed(d) : "—");
const uuid = () => crypto.randomUUID().replace(/-/g, "");

function healthTone(s: ServiceHealth): "good" | "warn" | "crit" {
  if (!s.reachable) return "crit";
  if ((s.error_rate ?? 0) >= 0.05 || (s.avg_latency_s ?? 0) >= 0.5) return "warn";
  return "good";
}

// ---------------------------------------------------------------- connection
function Connection({ onChange }: { onChange: () => void }) {
  const [op, setOp] = useState(getKey("operator"));
  const [ap, setAp] = useState(getKey("approver"));
  const [status, setStatus] = useState<string>("checking…");
  const [ok, setOk] = useState<boolean | null>(null);

  const check = useCallback(async () => {
    try {
      const [h, r] = await Promise.all([api.health(), api.ready()]);
      setOk(true);
      setStatus(`health ${h.data.status} · ready ${r.data.status} · env ${h.data.environment}`);
    } catch (e) {
      setOk(false);
      setStatus(describeError(e));
    }
  }, []);
  useEffect(() => { void check(); }, [check]);

  const save = (role: Role, v: string) => {
    if (v === getKey(role)) return;
    setKey(role, v);
    onChange();
  };
  return (
    <Panel title="Connection" note={API_BASE}
      right={<span className="mono text-[12px]" style={{ color: ok ? C.good : ok === false ? C.crit : C.muted }}>● {status}</span>}>
      <div className="grid sm:grid-cols-2 gap-3">
        {([["operator", op, setOp], ["approver", ap, setAp]] as const).map(([role, val, set]) => (
          <label key={role} className="text-[12px]" style={{ color: C.muted }}>
            {role} key (session only)
            <input type="password" value={val} autoComplete="off"
              onChange={(e) => set(e.target.value)} onBlur={(e) => save(role, e.target.value)}
              className="mono block w-full mt-1 px-2 py-1.5 rounded-md border text-[13px]"
              style={{ background: C.surface2, borderColor: C.border, color: C.ink }} />
          </label>
        ))}
      </div>
      <div className="mt-2"><Btn tone="plain" onClick={() => void check()}>re-check</Btn></div>
    </Panel>
  );
}

// ---------------------------------------------------------------- topology
function TopologyGraph({ topo }: { topo: Topology }) {
  // Column = dependency depth (callers left, dependencies right).
  const depth = useMemo(() => {
    const byName = new Map(topo.services.map((s) => [s.name, s]));
    const memo = new Map<string, number>();
    const d = (n: string, seen: Set<string>): number => {
      if (memo.has(n)) return memo.get(n)!;
      if (seen.has(n)) return 0;
      seen.add(n);
      const callers = topo.services.filter((s) => s.depends_on.includes(n));
      const v = callers.length ? 1 + Math.max(...callers.map((c) => d(c.name, seen))) : 0;
      memo.set(n, v);
      return v;
    };
    topo.services.forEach((s) => byName.has(s.name) && d(s.name, new Set()));
    return memo;
  }, [topo]);
  const cols = new Map<number, ServiceHealth[]>();
  topo.services.forEach((s) => {
    const c = depth.get(s.name) ?? 0;
    cols.set(c, [...(cols.get(c) ?? []), s]);
  });
  const W = 190, H = 74, GX = 60, GY = 22;
  const pos = new Map<string, { x: number; y: number }>();
  [...cols.entries()].forEach(([c, list]) => list.forEach((s, i) => pos.set(s.name, { x: c * (W + GX), y: i * (H + GY) })));
  const width = Math.max(...[...pos.values()].map((p) => p.x)) + W + 4;
  const height = Math.max(...[...pos.values()].map((p) => p.y)) + H + 4;
  return (
    <div className="overflow-x-auto">
      <svg width={width} height={height} role="img" aria-label="service dependency graph">
        {topo.services.flatMap((s) => s.depends_on.map((dep) => {
          const a = pos.get(s.name), b = pos.get(dep);
          if (!a || !b) return null;
          return <line key={`${s.name}-${dep}`} x1={a.x + W} y1={a.y + H / 2} x2={b.x} y2={b.y + H / 2}
            stroke="var(--muted)" strokeWidth={1.4} markerEnd="url(#arr)" />;
        }))}
        <defs>
          <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0,0 L10,5 L0,10 z" fill="var(--muted)" />
          </marker>
        </defs>
        {topo.services.map((s) => {
          const p = pos.get(s.name)!;
          const tone = C[healthTone(s)];
          return (
            <g key={s.name} transform={`translate(${p.x},${p.y})`}>
              <rect width={W} height={H} rx={8} fill="var(--surface-2)" stroke={tone} strokeWidth={2} />
              <text x={10} y={20} fontSize={13} fontWeight={600} fill="var(--ink)">{s.name}</text>
              <text x={10} y={40} fontSize={11.5} fill="var(--muted)" fontFamily="var(--mono)">
                {s.reachable ? `err ${fmtPct(s.error_rate)} · lat ${fmtNum(s.avg_latency_s)}s` : "UNREACHABLE"}
              </text>
              <text x={10} y={58} fontSize={11.5} fill={tone} fontFamily="var(--mono)">
                {healthTone(s) === "good" ? "healthy" : healthTone(s) === "warn" ? "anomalous" : "down / no data"}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

// ---------------------------------------------------------------- diagnosis view
function routeOf(d: Diagnosis): { path: string[]; reason: string | null } {
  const router = d.evidence.find((e) => e.source === "router");
  return {
    path: d.architecture.split("->"),
    reason: router ? router.observation : null,
  };
}

function DiagnosisView({ d, requestId }: { d: Diagnosis; requestId: string | null }) {
  const top = d.hypotheses[0];
  const { path, reason } = routeOf(d);
  const verdictTone = d.verdict === "healthy" ? "good" : d.verdict === "incident" ? "warn" : d.verdict ? "accent" : undefined;
  const spansByAgent = useMemo(() => {
    const m = new Map<string, typeof d.spans>();
    d.spans.forEach((s) => m.set(s.agent, [...(m.get(s.agent) ?? []), s]));
    return m;
  }, [d]);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone={verdictTone}>verdict: {d.verdict ?? (top ? "incident" : "none")}</Chip>
        <Chip tone={d.status === "validated" ? "good" : d.status === "rejected" ? "crit" : undefined}>status: {d.status}</Chip>
        {requestId && <Chip>request {requestId.slice(0, 12)}</Chip>}
      </div>

      {/* routing / agent path */}
      <div>
        <div className="text-[12px] mb-1" style={{ color: C.muted }}>Execution path</div>
        <div className="flex flex-wrap items-center gap-1.5">
          {path.map((p, i) => (
            <span key={i} className="flex items-center gap-1.5">
              {i > 0 && <span style={{ color: C.muted }}>→</span>}
              <Chip tone={i === path.length - 1 ? "accent" : undefined}>{p}</Chip>
            </span>
          ))}
        </div>
        {reason && <p className="mono text-[12px] mt-1.5" style={{ color: C.muted }}>router decision: {reason}</p>}
      </div>

      {/* root cause + confidence */}
      {top ? (
        <div className="rounded-md border p-3" style={{ borderColor: C.border, background: C.surface2 }}>
          <div className="text-[13px]"><b>{top.service}</b> · {top.fault_type}</div>
          <div className="flex flex-wrap items-center gap-2 mt-2">
            {d.cause_confirmed != null && (
              <Chip tone={d.cause_confirmed ? "good" : "warn"}>
                {d.cause_confirmed ? "fault type confirmed by evidence" : "fault type not confirmed: check before acting"}
              </Chip>
            )}
            <span className="mono text-[12px]" style={{ color: C.muted }} title="A score used for safety limits. It is not the chance of being right.">
              score {fmtNum(top.confidence)} (not a probability)
            </span>
          </div>
          <p className="text-[12.5px] mt-2 mb-0" style={{ color: C.muted }}>{top.rationale}</p>
          {d.hypotheses.length > 1 && (
            <p className="mono text-[11.5px] mt-1 mb-0" style={{ color: C.muted }}>
              alternatives: {d.hypotheses.slice(1).map((h) => `${h.service}/${h.fault_type} (${fmtNum(h.confidence)})`).join(", ")}
            </p>
          )}
        </div>
      ) : (
        <div className="rounded-md border p-3 text-[13px]" style={{ borderColor: C.border, background: C.surface2 }}>
          No root cause asserted{d.abstention_reason ? <> — <span style={{ color: C.muted }}>{d.abstention_reason}</span></> : "."}
        </div>
      )}
      {(d.also_check?.length ?? 0) > 0 && (
        <p className="text-[12.5px] m-0" style={{ color: C.warn }}>
          Also check: {d.also_check!.join(", ")}. This may be a second, separate problem.
        </p>
      )}
      {top && d.abstention_reason && (
        <p className="text-[12px] m-0" style={{ color: C.warn }}>abstention: {d.abstention_reason}</p>
      )}

      {/* cost / latency */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
        <Kv k="LLM calls" v={d.llm_calls} />
        <Kv k="tool calls" v={d.tool_calls} />
        <Kv k="tokens" v={d.tokens.toLocaleString()} />
        <Kv k="est. cost (list price)" v={`$${d.cost_usd.toFixed(5)}`} />
        <Kv k="latency" v={`${d.latency_s.toFixed(2)} s`} />
      </div>

      {/* distributed agent activity (A2A) */}
      {d.spans.length > 0 && (
        <div>
          <div className="text-[12px] mb-1" style={{ color: C.muted }}>
            Agent &amp; tool activity · trace {d.spans[0].trace_id}
            {d.a2a_timing.wall_s !== undefined && (
              <> · A2A wall {fmtNum(d.a2a_timing.wall_s)} s · transport {fmtNum((d.a2a_timing.transport_s ?? 0) * 1000, 0)} ms ·
              remote inference {fmtNum(d.a2a_timing.agent_inference_s)} s</>
            )}
          </div>
          {[...spansByAgent.entries()].map(([agent, spans]) => {
            const total = Math.max(...spans.map((s) => s.duration_s), 0.001);
            return (
              <div key={agent} className="mb-2">
                <div className="mono text-[12px]">{agent}</div>
                {spans.map((s) => (
                  <div key={s.name} className="flex items-center gap-2 text-[11.5px] mono">
                    <span className="w-[130px] shrink-0" style={{ color: C.muted }}>{s.name}</span>
                    <div className="flex-1 h-[6px] rounded-full overflow-hidden" style={{ background: C.border }}>
                      <div className="h-full" style={{ width: `${(s.duration_s / total) * 100}%`, background: s.error ? C.crit : C.accent }} />
                    </div>
                    <span className="w-[80px] text-right">{(s.duration_s * 1000).toFixed(1)} ms</span>
                    {s.calls !== undefined && <span className="w-[70px] text-right" style={{ color: C.muted }}>×{s.calls}{s.errors ? ` (${s.errors} err)` : ""}</span>}
                    {s.llm_attempts !== undefined && <span className="w-[70px] text-right" style={{ color: C.muted }}>{s.llm_attempts} LLM</span>}
                  </div>
                ))}
              </div>
            );
          })}
        </div>
      )}

      {/* evidence + citations */}
      <details open>
        <summary className="text-[12px] cursor-pointer" style={{ color: C.muted }}>
          Evidence ({d.evidence.length}) — cited sources the diagnosis may reference
        </summary>
        <ul className="list-none p-0 m-0 mt-2 flex flex-col gap-1.5">
          {d.evidence.map((e, i) => (
            <li key={i} className="text-[12px] rounded-md border px-2.5 py-1.5" style={{ borderColor: C.border }}>
              <span className="mono" style={{ color: C.accent }}>[{e.source}]</span>{" "}
              <span className="mono whitespace-pre-wrap" style={{ color: C.muted }}>
                {e.observation.length > 400 ? e.observation.slice(0, 400) + "…" : e.observation}
              </span>
            </li>
          ))}
        </ul>
      </details>
      {d.validation_notes.length > 0 && (
        <details>
          <summary className="text-[12px] cursor-pointer" style={{ color: C.muted }}>
            Validation notes ({d.validation_notes.length})
          </summary>
          <ul className="mono text-[11.5px] mt-1" style={{ color: C.muted }}>
            {d.validation_notes.map((n, i) => <li key={i}>{n}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- remediation
function ProposalDetail({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [p, setP] = useState<Proposal | null>(null);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await api.proposal(id);
      setP(r.data.proposal);
      setAudit(r.data.audit);
    } catch (e) { setErr(describeError(e)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    let failure: string | null = null;
    try { await fn(); } catch (e) { failure = describeError(e); }
    await load();
    setErr(failure); // after the reload, so a refused action stays visible
    setBusy(false);
    onChanged();
  };
  if (!p) return <Err msg={err} />;
  const verification = (p.result?.verification ?? null) as
    | { outcome?: string; recovered?: boolean; still_impaired?: string[]; details?: string } | null;
  return (
    <div className="flex flex-col gap-2 text-[12.5px]">
      <div className="flex flex-wrap gap-2 items-center">
        <Chip tone="accent">{p.action.action_type} → {p.action.target}</Chip>
        <Chip tone={p.state === "executed" ? "good" : ["failed", "rejected", "expired", "outcome_unknown"].includes(p.state) ? "crit" : "warn"}>
          {p.state}
        </Chip>
        <span className="mono" style={{ color: C.muted }}>action_id {p.action.action_id.slice(0, 12)}</span>
      </div>
      <div className="mono text-[11.5px]" style={{ color: C.muted }}>
        proposed by {p.proposed_by} · expires {new Date(p.expires_at).toLocaleTimeString()}
        {p.approved_by && ` · decided by ${p.approved_by}`}
        {p.approval_expires_at && ` · approval valid until ${new Date(p.approval_expires_at).toLocaleTimeString()}`}
      </div>
      {p.state === "proposed" && (
        <div className="flex gap-2 items-center flex-wrap">
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="decision note (optional)" maxLength={500}
            className="text-[12px] px-2 py-1 rounded-md border flex-1 min-w-[160px]"
            style={{ background: C.surface2, borderColor: C.border, color: C.ink }} />
          <Btn tone="good" disabled={busy} onClick={() => void act(() => api.decide(id, true, note))}>approve</Btn>
          <Btn tone="crit" disabled={busy} onClick={() => void act(() => api.decide(id, false, note))}>reject</Btn>
        </div>
      )}
      {p.state === "approved" && (
        <div><Btn tone="accent" disabled={busy} onClick={() => void act(() => api.execute(id))}>execute (approver)</Btn></div>
      )}
      {verification && (
        <div className="rounded-md border p-2" style={{ borderColor: C.border, background: C.surface2 }}>
          <b>Recovery verification:</b>{" "}
          <Chip tone={verification.outcome === "recovered" ? "good" : verification.outcome === "partial" ? "warn" : "crit"}>
            {verification.outcome ?? "unverified"}
          </Chip>
          {verification.still_impaired && verification.still_impaired.length > 0 &&
            <span className="mono ml-2" style={{ color: C.warn }}>still impaired: {verification.still_impaired.join(", ")}</span>}
          {verification.details && <div className="mono text-[11.5px] mt-1" style={{ color: C.muted }}>{verification.details}</div>}
        </div>
      )}
      {p.result && !verification && (
        <div className="mono text-[11.5px]" style={{ color: C.muted }}>result: {JSON.stringify(p.result)}</div>
      )}
      <Err msg={err} />
      <details>
        <summary className="text-[12px] cursor-pointer" style={{ color: C.muted }}>Audit trail ({audit.length})</summary>
        <ol className="mono text-[11.5px] mt-1" style={{ color: C.muted }}>
          {audit.map((a, i) => <li key={i}>{new Date(a.at).toLocaleTimeString()} · {a.actor} · <b>{a.event}</b> · {a.detail}</li>)}
        </ol>
      </details>
    </div>
  );
}

function Proposals({ refreshKey, onSelect, selected }: {
  refreshKey: number; onSelect: (id: string) => void; selected: string | null;
}) {
  const [list, setList] = useState<Proposal[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    api.proposals().then((r) => { setList(r.data); setErr(null); }).catch((e) => setErr(describeError(e)));
  }, [refreshKey, tick]);
  return (
    <Panel title="Remediation proposals" note="human-in-the-loop: operator proposes, a different approver decides"
      right={<Btn tone="plain" onClick={() => setTick((t) => t + 1)}>refresh</Btn>}>
      <Err msg={err} />
      {list.length === 0 && !err && <p className="text-[12.5px]" style={{ color: C.muted }}>No proposals yet.</p>}
      <div className="flex flex-col gap-2">
        {list.map((p) => (
          <div key={p.proposal_id} className="rounded-md border p-2.5"
            style={{ borderColor: selected === p.proposal_id ? C.accent : C.border }}>
            <button onClick={() => onSelect(p.proposal_id)}
              className="w-full text-left bg-transparent border-0 p-0 cursor-pointer" style={{ color: C.ink }}>
              <span className="mono text-[12px]">{p.incident_id}</span>{" "}
              <span className="text-[12px]" style={{ color: C.muted }}>· {p.action.action_type} {p.action.target} · </span>
              <Chip tone={p.state === "executed" ? "good" : p.state === "proposed" || p.state === "approved" ? "warn" : "crit"}>{p.state}</Chip>
            </button>
            {selected === p.proposal_id && (
              <div className="mt-2"><ProposalDetail id={p.proposal_id} onChanged={() => setTick((t) => t + 1)} /></div>
            )}
          </div>
        ))}
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------- benchmarks
function BenchTable({ rows, cols }: { rows: Record<string, unknown>[]; cols: [string, string, (v: unknown) => string][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px] mono border-collapse">
        <thead>
          <tr>{cols.map(([, h]) => <th key={h} className="text-left font-normal px-2 py-1 border-b" style={{ color: C.muted, borderColor: C.border }}>{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>{cols.map(([k, h, f]) => <td key={h} className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{f(r[k])}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const ci = (v: unknown) => (Array.isArray(v) ? `[${fmtPct(v[0])}, ${fmtPct(v[1])}]` : "—");
const str = (v: unknown) => (v === null || v === undefined ? "—" : String(v));

function BenchmarksPanel({ refreshKey }: { refreshKey: number }) {
  const [b, setB] = useState<Benchmarks | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.benchmarks().then((r) => { setB(r.data); setErr(null); }).catch((e) => setErr(describeError(e)));
  }, [refreshKey]);
  if (!b) return <Panel title="Benchmark comparison"><Err msg={err} />{!err && "loading…"}</Panel>;
  const live = (b.live as { rows: Record<string, unknown>[] } | undefined)?.rows ?? [];
  const det = (b.deterministic as { rows: Record<string, unknown>[] } | undefined)?.rows ?? [];
  const routing = (b.routing as { splits: Record<string, Record<string, Record<string, unknown>>> } | undefined)?.splits ?? {};
  const routingRows = Object.entries(routing).flatMap(([split, d]) =>
    ["evidence_router", "baseline_adaptive_router"].filter((k) => d[k]).map((k) => ({ split, router: k, ...d[k] })));
  const a2a = b.a2a_latency_breakdown as { per_investigation_wall_ms?: Record<string, Record<string, number>> } | undefined;
  return (
    <Panel title="Benchmark comparison" note="categories are never merged: live real-LLM, deterministic, routing">
      <h4 className="text-[13px] mt-0 mb-1">Live real-LLM (Gemini free tier)</h4>
      <p className="text-[11.5px] mt-0" style={{ color: C.muted }}>
        Accuracy among completed cases AND end-to-end success (operational failures count as failures). Single runs; overlapping CIs are not differences.
      </p>
      <BenchTable rows={live} cols={[
        ["run", "run", str], ["architecture", "architecture", str], ["cases", "completed", str],
        ["attempted_cases", "attempted", str], ["accuracy", "acc (completed)", fmtPct], ["accuracy_ci", "95% CI", ci],
        ["end_to_end_success", "end-to-end", fmtPct],
        ["first_attempt_end_to_end_success", "1st-attempt e2e", fmtPct],
        ["operational_failure_rate_per_run", "op. failure/run", fmtPct], ["false_positives", "healthy FP", str],
        ["mean_llm_calls", "LLM calls/case", (v) => fmtNum(v, 2)], ["mean_tokens", "tokens/case", (v) => fmtNum(v, 0)],
        ["total_cost_usd", "list-price $", (v) => fmtNum(v, 4)], ["p50_latency_s", "p50 s", (v) => fmtNum(v, 1)],
      ]} />
      <h4 className="text-[13px] mt-4 mb-1">Evidence router vs historical router (deterministic routing decisions)</h4>
      <BenchTable rows={routingRows} cols={[
        ["split", "split", str], ["router", "router", str], ["routing_accuracy", "routing acc", fmtPct],
        ["false_healthy_shortcuts", "false healthy", str], ["missed_escalations", "missed esc.", str],
        ["unnecessary_escalations", "unneeded esc.", str], ["zero_llm_share", "0-LLM share", fmtPct],
      ]} />
      <h4 className="text-[13px] mt-4 mb-1">Deterministic baselines ($0, CI-gated)</h4>
      <BenchTable rows={det} cols={[
        ["split", "split", str], ["architecture", "arch", str], ["accuracy", "accuracy", fmtPct],
        ["accuracy_ci", "95% CI", ci], ["false_positives", "healthy FP", str], ["unseen_accuracy", "unseen acc", fmtPct],
        ["unsafe_remediations_v2", "unsafe rem.", str],
      ]} />
      {a2a?.per_investigation_wall_ms && (
        <p className="mono text-[12px] mt-3" style={{ color: C.muted }}>
          A2A cost (offline, real containers): in-process p50 {a2a.per_investigation_wall_ms.v4e_path_in_process?.p50} ms vs
          A2A p50 {a2a.per_investigation_wall_ms.v5e_path_a2a?.p50} ms → extra {a2a.per_investigation_wall_ms.a2a_extra?.p50} ms / investigation
        </p>
      )}
      {b.missing.length > 0 && <p className="mono text-[11.5px]" style={{ color: C.warn }}>not yet measured: {b.missing.join(", ")}</p>}
    </Panel>
  );
}

// ---------------------------------------------------------------- page
export default function Console() {
  const [archs, setArchs] = useState<ArchInfo[]>([]);
  const [fixtures, setFixtures] = useState<Fixture[]>([]);
  const [mode, setMode] = useState<"replay" | "live">("replay");
  const [fixture, setFixture] = useState<string>("");
  const [arch, setArch] = useState("router_e");
  const [desc, setDesc] = useState("");
  const [topo, setTopo] = useState<Topology | null>(null);
  const [diag, setDiag] = useState<{ d: Diagnosis; rid: string | null } | null>(null);
  const [history, setHistory] = useState<HistoryRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [proposalMsg, setProposalMsg] = useState<string | null>(null);
  const [transport, setTransport] = useState<"direct" | "mcp">("direct");

  useEffect(() => {
    setErr(null); // keys may have changed: earlier auth errors are stale
    api.architectures().then((r) => setArchs(r.data)).catch((e) => setErr(describeError(e)));
    api.fixtures().then((r) => {
      setFixtures(r.data);
      // Keep the user's selection across refreshes; default only when unset.
      setFixture((cur) => {
        if (cur && r.data.some((f) => f.id === cur)) return cur;
        if (r.data.length) setDesc(r.data[0].symptom);
        return r.data[0]?.id ?? "";
      });
    }).catch((e) => setErr(describeError(e)));
  }, [refresh]);

  const fixtureArg = mode === "replay" ? fixture || null : null;
  useEffect(() => {
    let alive = true;
    const load = () => api.topology(fixtureArg).then((r) => alive && setTopo(r.data)).catch(() => alive && setTopo(null));
    void load();
    const t = mode === "live" ? setInterval(load, 5000) : undefined; // live health refresh
    return () => { alive = false; if (t) clearInterval(t); };
  }, [fixtureArg, mode, refresh]);

  useEffect(() => { api.history().then((r) => setHistory(r.data)).catch(() => setHistory([])); }, [refresh]);

  const body = (): DiagnoseBody => ({
    incident_id: `INC-${Date.now().toString(36)}`,
    description: desc || "unspecified symptoms",
    architecture: arch,
    fixture_case: fixtureArg,
    telemetry_transport: transport,
  });

  // Replay without a case would be sent as a LIVE request: never allow it.
  const missingCase = mode === "replay" && !fixtureArg;

  const run = async () => {
    if (missingCase) return;
    setBusy(true); setErr(null);
    try {
      const r = await api.diagnose(body());
      setDiag({ d: r.data, rid: r.requestId });
    } catch (e) { setErr(describeError(e)); }
    setBusy(false); setRefresh((x) => x + 1);
  };
  const propose = async () => {
    if (missingCase) return;
    setBusy(true); setErr(null); setProposalMsg(null);
    try {
      const r = await api.propose(body(), uuid());
      if (r.data.proposal) { setSelected(r.data.proposal.proposal_id); setProposalMsg(`proposal ${r.data.proposal.state}`); }
      else setProposalMsg(`no action proposed: ${r.data.reason ?? "—"}`);
      // Show exactly the diagnosis this proposal was based on.
      if (r.data.record_id) await openHistory(r.data.record_id);
    } catch (e) { setErr(describeError(e)); }
    setBusy(false); setRefresh((x) => x + 1);
  };
  const openHistory = async (id: string) => {
    try { const r = await api.historyItem(id); setDiag({ d: r.data.diagnosis, rid: r.data.request_id }); }
    catch (e) { setErr(describeError(e)); }
  };

  const usage = useMemo(() => {
    const n = history.length;
    const sum = (f: (h: HistoryRow) => number) => history.reduce((a, h) => a + f(h), 0);
    return {
      n,
      llm: sum((h) => h.llm_calls), tokens: sum((h) => h.tokens), cost: sum((h) => h.cost_usd),
      lat: n ? sum((h) => h.latency_s) / n : 0,
      zero: history.filter((h) => h.llm_calls === 0).length,
    };
  }, [history]);
  const selArch = archs.find((a) => a.id === arch);

  return (
    <div className="flex flex-col gap-4 py-6">
      <Connection onChange={() => setRefresh((x) => x + 1)} />

      <Panel title="Service health & dependencies"
        note={topo ? (topo.mode === "live" ? "live from the simulation (auto-refresh 5 s)" : `replayed telemetry · ${topo.mode}`) : "unavailable"}>
        {topo ? <TopologyGraph topo={topo} /> : <p className="text-[12.5px]" style={{ color: C.muted }}>Topology unavailable (check the connection and operator key).</p>}
      </Panel>

      <Panel title="Investigate an incident" note="replay = recorded dev-split telemetry (no simulation needed); live = the running simulation">
        <div className="grid sm:grid-cols-4 gap-3 text-[12px]" style={{ color: C.muted }}>
          <label>mode
            <select value={mode} onChange={(e) => setMode(e.target.value as "replay" | "live")}
              className="block w-full mt-1 px-2 py-1.5 rounded-md border" style={{ background: C.surface2, borderColor: C.border, color: C.ink }}>
              <option value="replay">replay (dev fixture)</option>
              <option value="live">live simulation</option>
            </select>
          </label>
          {mode === "replay" && (
            <label>fixture case
              <select value={fixture} onChange={(e) => { setFixture(e.target.value); setDesc(fixtures.find((f) => f.id === e.target.value)?.symptom ?? ""); }}
                className="block w-full mt-1 px-2 py-1.5 rounded-md border mono" style={{ background: C.surface2, borderColor: C.border, color: C.ink }}>
                {fixtures.map((f) => <option key={f.id} value={f.id}>{f.id}</option>)}
              </select>
            </label>
          )}
          <label>architecture
            <select value={arch} onChange={(e) => setArch(e.target.value)}
              className="block w-full mt-1 px-2 py-1.5 rounded-md border mono" style={{ background: C.surface2, borderColor: C.border, color: C.ink }}>
              {archs.map((a) => <option key={a.id} value={a.id}>{a.id} — {a.family}</option>)}
            </select>
          </label>
          <label>telemetry transport
            <select value={transport} onChange={(e) => setTransport(e.target.value as "direct" | "mcp")}
              className="block w-full mt-1 px-2 py-1.5 rounded-md border" style={{ background: C.surface2, borderColor: C.border, color: C.ink }}>
              <option value="direct">direct tool calls</option>
              <option value="mcp">MCP (client → OpsPilot MCP server)</option>
            </select>
          </label>
        </div>
        {selArch && (
          <p className="text-[12px] mt-2 mb-0" style={{ color: C.muted }}>
            {selArch.description} {selArch.uses_llm ? <Chip tone="warn">may call the LLM (free-tier quota)</Chip> : <Chip tone="good">no LLM</Chip>}
          </p>
        )}
        <textarea value={desc} onChange={(e) => setDesc(e.target.value)} rows={3} maxLength={4000}
          className="w-full mt-3 px-2 py-1.5 rounded-md border text-[13px]" style={{ background: C.surface2, borderColor: C.border, color: C.ink }}
          aria-label="incident description" />
        <div className="flex gap-2 mt-2 flex-wrap">
          <Btn onClick={() => void run()} disabled={busy || missingCase}>{busy ? "running…" : "diagnose"}</Btn>
          <Btn tone="warn" onClick={() => void propose()} disabled={busy || missingCase}>diagnose + propose remediation</Btn>
        </div>
        {proposalMsg && <p className="mono text-[12px] mt-2" style={{ color: C.muted }}>{proposalMsg}</p>}
        <Err msg={err} />
      </Panel>

      {diag && (
        <Panel title={`Diagnosis · ${diag.d.incident_id}`} note="root cause, confidence/abstention, route, evidence, agent activity">
          <DiagnosisView d={diag.d} requestId={diag.rid} />
        </Panel>
      )}

      <Proposals refreshKey={refresh} selected={selected} onSelect={(id) => setSelected(selected === id ? null : id)} />

      <Panel title="Incident history" note="durable (SQLite); click a row to reopen its diagnosis">
        <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 mb-3">
          <Kv k="diagnoses" v={usage.n} />
          <Kv k="answered with 0 LLM calls" v={usage.n ? `${usage.zero}/${usage.n}` : "—"} />
          <Kv k="LLM calls" v={usage.llm} />
          <Kv k="tokens" v={usage.tokens.toLocaleString()} />
          <Kv k="cost · mean latency" v={`$${usage.cost.toFixed(4)} · ${usage.lat.toFixed(2)}s`} />
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-[12px] mono border-collapse">
            <thead>
              <tr>{["time", "incident", "mode", "architecture / route", "verdict", "root cause", "conf", "LLM", "latency"].map((h) =>
                <th key={h} className="text-left font-normal px-2 py-1 border-b" style={{ color: C.muted, borderColor: C.border }}>{h}</th>)}</tr>
            </thead>
            <tbody>
              {history.map((h) => (
                <tr key={h.record_id} onClick={() => void openHistory(h.record_id)} className="cursor-pointer">
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{new Date(h.at).toLocaleTimeString()}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.incident_id}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.mode}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.architecture}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.verdict ?? "—"}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.service ? `${h.service}/${h.fault_type}` : "—"}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{fmtNum(h.confidence)}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.llm_calls}</td>
                  <td className="px-2 py-1 border-b" style={{ borderColor: C.border }}>{h.latency_s.toFixed(2)}s</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <BenchmarksPanel refreshKey={refresh} />
    </div>
  );
}
