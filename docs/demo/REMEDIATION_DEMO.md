# Live browser remediation demo (simulated infrastructure)

Recorded 2026-12-14 (IST) on the M1 / Colima host, driven through the operator
console with Playwright. Screenshot: [`remediation-demo.png`](remediation-demo.png).
No LLM call was made: the diagnoses shown used deterministic paths (the
Pacific-day quota was deliberately blocked, see "LLM routing" below).

## What it shows

| Step | Component | Observed |
|---|---|---|
| Fault injection | simulation `/_control/fault` | payment-service `error` (rate 1.0), **left active**; checkout returned 502 before remediation |
| Live topology | console graph (5 s refresh) | all three services anomalous (cascade) |
| Diagnosis | `v1_log_rules` (and `router_e` → deterministic probe) over **MCP** | root cause payment-service / error; 4–10 MCP tool calls, 0 errors, 0 LLM calls |
| Proposal | operator key | `restart_service → payment-service`, deterministic authorization within policy |
| Separation of duties | API | operator approving → **403**; executing before approval → **409** |
| HITL approval | approver key, in the console | approved with a note; approval bound to `action_id` with expiry |
| Safe execution | `DockerRestartExecutor` | `docker compose restart payment-service` (only allowed targets) |
| Recovery verification | `RecoveryVerifier` | **recovered**: fresh post-restart traffic, error rate 0.00; dependants cleared on fresh traffic |
| After | simulation | fault list empty; checkout 200 ×3 |
| Audit | proposal audit trail | proposed → approved → executing → dispatched → executed (+ verification JSON) |

## Findings from running it live (fixed or recorded)

1. **Verifier defect (fixed, `fd3fc8e`).** Upstream dependants were judged on the
   delta from *before* the remediation, which also holds requests that failed
   *during* the restart; they were counted forever, so a healthy system was
   reported **partial**. Now a dependant flagged that way is re-judged on a
   sliding window and cleared only by fresh, clean traffic (silence never clears
   it). Regression tests cover cleared / still failing / silence.
2. **Demo-tool defect (fixed, `9dc4ea3`).** `run_scenario --keep-fault` did not
   keep the fault (the scenario cleared it inline). In the first two demo runs
   the fault was therefore already gone before the restart, so those runs did
   **not** demonstrate causal recovery; they did expose finding 1. The run in
   the table above was repeated with the fault verified active (502) right
   before execution.
3. **Conservative abstention (by design, not changed).** One proposal attempt
   abstained ("evidence does not corroborate error at payment-service"): the
   fault had just been injected after a long healthy period, so cumulative
   counters showed error_rate 0.12 and no payment log evidence yet. A minute
   later the same request was corroborated. The planner is frozen code for the
   held-out evaluation, so this is recorded as a limitation (cumulative-counter
   dilution), not tuned.
4. **No fresh traffic → "unverified" (by design).** Without traffic after the
   restart the verifier refuses to claim recovery. The demo runs a 1 req/s
   background load (`make sim-traffic`) standing in for organic traffic.
5. **LLM routing under an exhausted quota.** With the Pacific-day budget blocked,
   `router_e` escalating to its LLM tier was refused by the global quota gate
   **before any provider call** and surfaced as a typed 502 in the console.

## Reproduce

Ports 8080/8000/5173 may be taken by other local stacks; the offset avoids them
without touching them.

```bash
make sim-up SIM_PORT_OFFSET=100                 # simulation on 8180-8182
make sim-smoke SIM_PORT_OFFSET=100
make sim-traffic SIM_PORT_OFFSET=100 SECONDS=600 &   # background load

# API (separate terminal). Generate two throwaway keys; keep them out of history.
export OPSPILOT_API_KEY=<operator> OPSPILOT_APPROVER_API_KEY=<approver>
OPSPILOT_API_PORT=8010 OPSPILOT_SIM_PORT_OFFSET=100 \
OPSPILOT_REMEDIATION_EXECUTION_ENABLED=true \
OPSPILOT_API_CORS_ORIGINS='["http://127.0.0.1:5174"]' \
OPSPILOT_LLM__QUOTA_DB=benchmarks/live/quota.db OPSPILOT_LLM__QUOTA_SOURCE=demo-api \
  uv run python -m opspilot_ai.api

# Console
cd frontend && VITE_API_BASE=http://127.0.0.1:8010 npx vite --port 5174 --host 127.0.0.1

# Fault, left active for the remediation to clear
uv run python simulation/scenarios/run_scenario.py \
  --scenario payment-error-cascade --port-offset 100 --keep-fault
```

In the console: enter both keys → mode *live simulation* → transport *MCP* →
architecture `v1_log_rules` (no LLM) or `router_e` (may use the quota) →
**diagnose + propose remediation** → **approve** → **execute (approver)** →
read *Recovery verification* and the audit trail. `make sim-down` when done.
