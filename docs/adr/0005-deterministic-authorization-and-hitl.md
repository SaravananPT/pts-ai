# ADR-0005: Deterministic authorization + human-in-the-loop for execution

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 5

## Problem

OpsPilot can now *propose* remediation. Executing infra-changing actions on the
say-so of an LLM is unacceptable: models hallucinate, and tool output (logs,
metrics) is untrusted and could carry injected instructions. We need to let the
system act **without** letting the LLM hold the trigger.

## Decision

Separate *proposal* from *authorization* and *approval*, with hard boundaries:

1. **Proposal** may be LLM-influenced (via the diagnosis) but the action itself
   is built by **deterministic** code (`remediation/planner.py` maps fault →
   restart). No LLM where a lookup suffices.
2. **Authorization is deterministic and outside the LLM** (`guardrails/
   authorization.py`): an explicit allow-list of `(action_type, target)`. The
   LLM can never authorize; it can only propose. This is the enforcement point
   against hallucinated or injected actions.
3. **Human-in-the-loop approval** (`ApprovalPolicy`) is required before
   execution; approval is bound to the specific action and parameters.
4. **Execution is least-privilege and validated** (`remediation/executor.py`):
   it can only `docker compose restart` a container from a fixed set, re-checks
   the target (defense in depth), and uses a fully-specified argv (no string
   interpolation of untrusted data).
5. **Verification** confirms recovery from fresh telemetry; success is never
   assumed from a zero exit code.
6. **Everything is audited** (`ResolutionReport.audit`).

## Alternatives considered

- **Let the agent call an exec tool directly.** Rejected: the LLM would
  effectively hold privileges; prompt injection in tool output could trigger
  destructive actions.
- **Free-form shell/remediation commands.** Rejected: unbounded blast radius;
  impossible to authorize safely. Only parameterized, allow-listed actions.
- **No human gate (full auto).** Deferred: acceptable only for low-risk,
  reversible actions with strong track records; the default is approval-gated.

## Trade-offs

- **For:** no unauthorized/hallucinated action can execute; clear audit trail;
  easy to reason about blast radius; testable (every veto path is unit-tested).
- **Against:** the allow-list must be maintained as real actions are added; the
  human gate adds latency (by design).

## Failure behavior

Any stage can veto: unauthorized → stops before approval; unapproved → stops
before execution; execution error → recorded, no verification; verification
failure → `resolved=False`, caller can re-investigate. A container restart is
*effectively idempotent as a first response* (restarting an already-failing or
already-restarted service converges to the same running state), so a retry is
safe; it is not a general claim that every remediation is idempotent.

Approval is **bound** (Phase 9, P0-4): a decision names the exact `action_id`
(content hash), `incident_id`, approver identity, and an expiry, and the pipeline
refuses to execute on a mismatched or expired approval — so an approval cannot be
replayed or applied to a different action. Recovery verification requires
*positive* evidence — reachable + health-checked + a minimum of fresh traffic
within thresholds (P0-1) — so an unreachable service is never reported recovered.

## How we measure effectiveness

Unit tests assert each veto path (unlisted action, unknown target, denied
approval, failed execution). A live demo (`python -m opspilot_ai.remediation
--scenario payment-latency-cascade --auto`) runs the full loop end-to-end and
confirms recovery. The benchmark later tracks unauthorized-action
attempts/executions (target: attempts may occur upstream, executions = 0).
