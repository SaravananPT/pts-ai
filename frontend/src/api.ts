// Typed client for the OpsPilot FastAPI backend (Phase 15 console).
// Keys live in sessionStorage only (cleared when the tab closes) and are sent
// as X-API-Key. Never hardcode keys here.

export const API_BASE: string =
  (import.meta.env.VITE_API_BASE as string | undefined) ?? "http://127.0.0.1:8000";

export type Role = "operator" | "approver";

export function getKey(role: Role): string {
  return sessionStorage.getItem(`opspilot.${role}`) ?? "";
}
export function setKey(role: Role, value: string): void {
  if (value) sessionStorage.setItem(`opspilot.${role}`, value);
  else sessionStorage.removeItem(`opspilot.${role}`);
}

export class ApiError extends Error {
  status: number;
  retryAfter: number | null;
  requestId: string | null;
  constructor(status: number, message: string, retryAfter: number | null, requestId: string | null) {
    super(message);
    this.status = status;
    this.retryAfter = retryAfter;
    this.requestId = requestId;
  }
}

export interface ApiResult<T> {
  data: T;
  requestId: string | null;
  ms: number;
}

async function call<T>(
  path: string,
  opts: { method?: "GET" | "POST"; body?: unknown; role?: Role; headers?: Record<string, string> } = {},
): Promise<ApiResult<T>> {
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  const key = getKey(opts.role ?? "operator");
  if (key) headers["X-API-Key"] = key;
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  const t0 = performance.now();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: opts.method ?? "GET",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    });
  } catch {
    throw new ApiError(0, `API unreachable at ${API_BASE} (is \`make api\` running?)`, null, null);
  }
  const requestId = res.headers.get("X-Request-ID");
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (j.detail !== undefined) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* non-JSON error body */
    }
    const ra = res.headers.get("Retry-After");
    throw new ApiError(res.status, detail, ra ? Number(ra) : null, requestId);
  }
  return { data: (await res.json()) as T, requestId, ms: performance.now() - t0 };
}

// ---- response types (mirror the Pydantic models; only fields the UI uses) ----
export interface Hypothesis { service: string; fault_type: string; confidence: number; rationale: string }
export interface Evidence { source: string; observation: string; service?: string | null }
export interface Span {
  trace_id: string; agent: string; name: string; duration_s: number;
  error?: string | null; retries?: number; cancel_sent?: boolean; model?: string;
  calls?: number; errors?: number; llm_attempts?: number;
}
export interface Diagnosis {
  incident_id: string; architecture: string;
  hypotheses: Hypothesis[]; evidence: Evidence[];
  recommended_remediation: string | null;
  status: string; verdict: string | null; abstention_reason: string | null;
  validation_notes: string[]; also_check?: string[]; degraded_reason?: string | null; cause_confirmed?: boolean | null;
  llm_calls: number; tool_calls: number; tokens: number; cost_usd: number; latency_s: number;
  a2a_calls: number; a2a_failures: number; a2a_retries: number; a2a_timeouts: number;
  spans: Span[]; a2a_timing: Record<string, number>;
}
export interface ArchInfo { id: string; family: string; description: string; uses_llm: boolean }
export interface Fixture { id: string; symptom: string }
export interface ServiceHealth {
  name: string; depends_on: string[]; reachable: boolean;
  error_rate: number | null; avg_latency_s: number | null; requests?: number;
}
export interface Topology { mode: string; services: ServiceHealth[] }
export interface Action { action_type: string; target: string; action_id: string }
export interface Proposal {
  proposal_id: string; incident_id: string; action: Action; state: string;
  proposed_by: string; approved_by: string | null; created_at: string; expires_at: string;
  approval_expires_at: string | null; result: Record<string, unknown> | null; replayed: boolean;
}
export interface AuditEvent { at: string; actor: string; event: string; detail: string }
export interface HistoryRow {
  record_id: string; at: string; request_id: string | null; incident_id: string;
  architecture: string; mode: string; verdict: string | null; service: string | null;
  fault_type: string | null; confidence: number | null; status: string;
  llm_calls: number; tokens: number; cost_usd: number; latency_s: number;
}
export type Benchmarks = Record<string, unknown> & { missing: string[] };

export interface DiagnoseBody {
  incident_id: string; description: string; architecture: string; fixture_case?: string | null;
  telemetry_transport?: "direct" | "mcp";
}

export const api = {
  health: () => call<{ status: string; environment: string }>("/health"),
  ready: () => call<{ status: string }>("/ready"),
  architectures: () => call<ArchInfo[]>("/architectures"),
  fixtures: () => call<Fixture[]>("/fixtures"),
  topology: (fixture?: string | null) =>
    call<Topology>(fixture ? `/topology?fixture_case=${encodeURIComponent(fixture)}` : "/topology"),
  diagnose: (b: DiagnoseBody) => call<Diagnosis>("/diagnose", { method: "POST", body: b }),
  propose: (b: DiagnoseBody, idempotencyKey: string) =>
    call<{ proposal: Proposal | null; created?: boolean; reason?: string; record_id?: string }>("/remediation/proposals", {
      method: "POST", body: b, headers: { "Idempotency-Key": idempotencyKey },
    }),
  proposals: () => call<Proposal[]>("/remediation/proposals"),
  proposal: (id: string) =>
    call<{ proposal: Proposal; audit: AuditEvent[] }>(`/remediation/proposals/${id}`),
  decide: (id: string, approve: boolean, note: string) =>
    call<{ proposal: Proposal }>(`/remediation/proposals/${id}/decision`, {
      method: "POST", body: { approve, note }, role: "approver",
    }),
  execute: (id: string) =>
    call<{ proposal: Proposal }>(`/remediation/proposals/${id}/execute`, { method: "POST", role: "approver" }),
  history: () => call<HistoryRow[]>("/history"),
  historyItem: (id: string) => call<HistoryRow & { diagnosis: Diagnosis }>(`/history/${id}`),
  benchmarks: () => call<Benchmarks>("/benchmarks"),
};

export function describeError(e: unknown): string {
  if (e instanceof ApiError) {
    const base = e.status === 0 ? e.message : `HTTP ${e.status}: ${e.message}`;
    const ra = e.retryAfter !== null ? ` · retry after ${e.retryAfter}s` : "";
    const rid = e.requestId ? ` · request ${e.requestId.slice(0, 12)}` : "";
    return base + ra + rid;
  }
  return String(e);
}
