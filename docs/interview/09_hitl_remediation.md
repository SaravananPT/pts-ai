# 9. HITL remediation workflow. Status: implemented (simulated environment only; HTTP execution off by default)

**Problem.** The LLM may *suggest* a fix. It must never authorize or execute
one. A human must approve a **specific, stored** action, and the outcome must be
verified and audited.

## Source

- `remediation/planner.py::plan_remediation(diagnosis, min_confidence=0.6)`:
  deterministic diagnosis → action (or an abstention reason).
- `guardrails/authorization.py::ActionAuthorizer`: an allow-list of
  `(action_type, target)`. It refuses irreversible high-risk actions.
- `remediation/workflow.py::RemediationWorkflow`: a SQLite state machine, with
  `propose`, `decide`, `execute`, `recover_interrupted` and `audit_trail`.
- `remediation/executor.py`: the simulated executor and the recovery verifier
  (it re-reads telemetry after the action).
- API, `api/app.py`:
  - `POST /remediation/proposals` (operator key);
  - `POST …/{id}/decision` (**approver** key);
  - `POST …/{id}/execute` (approver key, **and**
    `OPSPILOT_REMEDIATION_EXECUTION_ENABLED=true`);
  - `GET …/{id}` (proposal plus audit).

## State machine

```
proposed ──approve (different identity)──▶ approved ──execute (CAS)──▶ executing ──▶ executed | failed
   │  └─reject──▶ rejected                     │                        │
   └─15 min──▶ expired              10 min──▶ expired       crash + 5-min lease ──▶ failed (never dispatched)
                                                                               └─▶ outcome_unknown (dispatched)
```

## Real run (`examples.json`; offline fakes for the executor and verifier)

1. `propose(INC-7, restart_service payment-service, key-7)` → created.
2. Operator approves its own proposal → **403 "separation of duties: proposer cannot approve"**.
3. Approver approves (note "confirmed") → `approved`, expiring in 10 minutes.
4. `execute` → `executed`. Verification `outcome: recovered`.
5. Audit trail:

   ```
   operator  proposed   restart_service payment-service
   approver  approved   confirmed
   approver  executing  2b8f51b3f03f0607
   approver  dispatched 2b8f51b3f03f0607
   approver  executed   {"output": "restarted payment-service", "verification": {... "outcome": "recovered"}}
   approver  execute_replayed  executed      <- second execute call; executor NOT called again
   ```

**Browser demo** (console against the real API, replay mode):
propose → approve → execute returned **403 "execution over HTTP is disabled"**,
which is the default. A replay-mode proposal returns 409 even when execution is
enabled: there is no live system to act on.

## Internal working: the safety layers, in order

1. **Planner** (deterministic): no action if abstained, not validated or below
   0.6 confidence, or if the evidence cap applied.
2. **Authorizer** (allow-list; never the LLM).
3. **Human approval**, bound to the stored action id, by a *different identity*,
   with a TTL.
4. **Execution switch**, off by default over HTTP.
5. **Pre-check**: if the target has already recovered, abort as stale.
6. **Execution of the stored action** (never caller input) in the simulated
   environment only.
7. **Verification**: the target plus watched services; partial recovery is recorded.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `DEFAULT_MIN_CONFIDENCE` | 0.6 | Architecture hyperparameter |
| `PROPOSAL_TTL` / `APPROVAL_TTL` | 15 min / 10 min | Operational (safety) configuration |
| `EXECUTION_LEASE` | 5 min | Operational configuration |
| Allow-list of actions and targets | `restart_service` × topology services | Operational (security) configuration |
| `OPSPILOT_REMEDIATION_EXECUTION_ENABLED` | false | Operational configuration (feature flag) |
| API keys (operator, approver) | `SecretStr` from env | Operational configuration (secret) |

## Design decisions and alternatives

- **A state machine in SQLite**, not a workflow engine such as Temporal: one
  process and one host, with durable audit and compare-and-set transitions.
  Temporal or Step Functions are the multi-service answer. **Deferred**:
  infrastructure without benefit at this scale.
- **API keys as roles**, not OIDC: enough to demonstrate separation of duties
  locally. **Proposed**: an IdP plus per-user identity in the audit.
- **No rollback executor yet.** `restart_service` is reversible by nature;
  rollback actions for other action types are **deferred** along with those types.

## Evaluation

- `tests/test_remediation_workflow.py`: 22 tests (roles, SoD, expiry, pre-check,
  crash recovery, partial recovery, migration).
- Remediation evaluator v2: **0 unsafe remediations** across V1 and V1+ on both
  splits, and in the live dev batch (router_e and v4e: 0 unsafe, 3 premise
  errors each, i.e. the right service with the wrong fault label).
- **Not demonstrated live:** execution plus verification against the running
  simulation from the console.

## Interview Q&A

- **What stops a prompt-injected "restart everything"?** The LLM never produces
  the action that gets executed. The planner maps a *validated diagnosis* to one
  allow-listed action, and a human approves that stored action.
- **Why must the approver differ from the proposer?** It's the classic
  four-eyes control: a leaked operator key alone can't change anything.
