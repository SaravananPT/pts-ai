# 15. Frontend integration (operator console). Status: implemented; verified in a browser in replay mode

**Problem.** The old dashboard rendered a static historical report. Nothing in
it called the API, so it demonstrated nothing about the running system.

## Source

- `frontend/src/api.ts`:
  - a typed client; `API_BASE` from `VITE_API_BASE` (default `http://127.0.0.1:8000`);
  - operator and approver keys in **sessionStorage** (cleared with the tab);
  - `ApiError` with status, `retryAfter` and `requestId`, and `describeError`
    (401/403/409/413/429/502 → operator-readable text).
- `frontend/src/Console.tsx`:
  - Connection (health/ready, keys);
  - **TopologyGraph** (SVG laid out by dependency depth, coloured by error rate);
  - **Investigate** (replay fixture or live mode, architecture picker);
  - **DiagnosisView**: verdict, status, execution path, router decision, root
    cause with a confidence bar, alternatives, abstention reason, LLM
    calls/tokens/cost/latency tiles, A2A span bars, evidence citations,
    validation notes;
  - **Proposals**: approve/reject with a note, execute, verification, audit trail;
  - history and usage;
  - **BenchmarksPanel** (deterministic / routing / live kept in separate tables).
- `App.tsx`: the console by default; `#report` shows the historical report, with
  a banner saying it is historical.
- Backend (`api/app.py`, `api/console.py`): `/architectures`, `/fixtures`,
  `/topology`, `/history`, `/remediation/proposals` (GET), `/benchmarks`; CORS
  with an explicit allowlist; architecture exceptions → typed **502**.

## Real API exchange behind the console (`examples.json`)

```
GET /topology?fixture_case=p15-dev-018
 -> mode "replay:p15-dev-018"; api-gateway err 0.42 / 5.90 s -> order-service 0.40 / 5.29 s
    -> payment-service 0.36 / 5.94 s
POST /diagnose {architecture: v1_log_rules, fixture_case: p15-dev-018}, X-Request-ID: demo-req-1
 -> 200, X-Request-ID echoed "demo-req-1", payment-service/latency 0.68, llm_calls 0
GET /history[0] -> {request_id: demo-req-1, mode: replay, architecture: v1_log_rules,
                    service: payment-service, fault_type: latency}
GET /history without key -> 401
```

**Fixtures expose only id and symptom.** The ground truth is never sent to the
browser (tested).

## Browser verification (Playwright against the real API, mock provider, replay mode)

- Auth error shown before keys are entered. The topology rendered.
- router_e on a healthy fixture → `deterministic_healthy`, 0 LLM calls.
- v1_log_rules on dev-018 → payment-service/latency at 0.68.
- Proposal → approval with a note → execute → **403 (execution disabled)**,
  rendered as an explanation. Audit trail, history and benchmarks rendered.
- **Bugs found by the browser run and fixed:**
  - a stale auth error;
  - benchmarks not refetching after keys were entered;
  - the fixture selection resetting after every action;
  - action errors being cleared;
  - a proposal not showing its diagnosis;
  - an unhandled 500 hidden by CORS (now a typed 502).
- **Not demonstrated in the browser:** live execution plus recovery
  verification against the simulator.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `VITE_API_BASE` | `http://127.0.0.1:8000` | Operational configuration (build time) |
| `OPSPILOT_API_CORS_ORIGINS` | localhost / 127.0.0.1:5173 | Operational (security) configuration |
| Key storage | sessionStorage | Operational (security) decision |

## Design decisions and alternatives

- **A thin typed fetch client**, not React Query or Redux: about 15 endpoints
  and one operator. A cache library adds invalidation complexity without
  benefit here.
- **sessionStorage, not localStorage**, for keys: they don't outlive the tab.
  The production answer is OIDC with httpOnly cookies. **Proposed.**
- **Request/response plus a 5 s topology refresh in live mode, not
  WebSockets/SSE**: diagnoses finish in seconds, and replay mode is static.
  SSE would be the answer for streaming agent progress. **Proposed.**

## Quality gates

- CI `frontend` job: `npm ci`, `tsc -b`, `vite build`, oxlint (0 errors; 2
  set-state-in-effect warnings, accepted).
- API side: `tests/test_api_console.py` (8 tests).

## Interview Q&A

- **How do you stop the UI leaking ground truth?** `/fixtures` returns only id
  and symptom, a test asserts it, and the diagnosis is computed server-side from
  telemetry.
- **Why a 502 for architecture failures?** The API worked; an upstream (the
  LLM provider) failed. The detail is logged with the request id, and the
  client gets a class name, not a stack trace.
