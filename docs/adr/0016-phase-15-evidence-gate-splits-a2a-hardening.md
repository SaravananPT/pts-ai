# ADR-0016 — Phase 15: evidence-gated reasoning, held-out evaluation, A2A container and auth hardening

**Status:** Accepted (Phases A–C of `docs/TECHNICAL_AUDIT_P15.md`)
**Date:** 2026-12-14

## 1. Deterministic evidence gate for V4/V5 (`guardrails/evidence_validation.py`)

**Problem.** V4 reported a root cause on 4 of 4 healthy production cases, and V3 on
4 of 4 (frozen snapshot). Root cause: the RCA schemas *required*
`root_cause_service`, so "healthy" could only be expressed as the string `"none"`
or as a guessed service. A further problem: nothing checked that a claimed fault
was supported by the evidence the model was shown.

**Decision.**
- Add an explicit `verdict` (INCIDENT / HEALTHY / INSUFFICIENT_EVIDENCE) and
  ID-tagged evidence lines.
- Add a deterministic gate that, outside the LLM, rejects a claim when:
  - the service is unknown;
  - the fault type is unsupported;
  - no cited evidence exists;
  - there is no customer impact;
  - the claimed service is not abnormal.
- Confidence is capped when the fault is uncorroborated (0.5) or contradicted
  (0.3).
- Malformed output becomes "no valid model output", never a guess.
- Delivered as a new **profile** (`v4e`/`v5e`). The historical V4/V5 prompts are
  byte-for-byte unchanged, which golden hashes prove, so the frozen results stay
  attributable.

**Alternatives.**
- *Prompt-only fix ("say healthy if healthy"):* untestable without live calls,
  and a model can still ignore it.
- *LLM-as-judge critic:* more calls and cost, and the judge is itself unvalidated.
- *Threshold tuning on the eval set:* overfitting.

The gate thresholds (5% errors / 0.5 s) were set *a priori* from the anomaly
definition. They were not tuned on any split.

**Trade-offs.**
- The gate is not an oracle. It rejects only 14–21% of wrong-service claims,
  because a symptom service is genuinely abnormal.
- The gate can turn a correct-but-weakly-evidenced answer into an abstention. In
  the historical replay this happened 0 times, while 13 wrong answers were removed.

**Measured by.** `phase15_eval` (gate pass/reject rates with Wilson CIs) and a
post-hoc replay over the frozen outputs. Live `v4e`/`v5e` accuracy is
**unmeasured**; it needs a live pilot.

## 2. Separate dev / held-out splits (`evaluation/split_catalog.py`)

**Problem.** A single suite is used both to improve the system and to report it,
which leaks.

**Decision.**
- Two 54-case splits with the same family mix.
- The held-out split includes 6 fault mechanisms that never appear in dev.
- Snapshot hashes are committed. A CI gate reproduces the results.
- Selective-prediction metrics are reported separately from overall accuracy:
  coverage, accuracy-when-answered, abstention kinds, ECE, Brier.

## 3. V5 container: root cause, not a restart policy

**Problem.** The containerized specialists "self-exited with code 0" and live
calls were cut mid-stream.

**Root cause (reproduced).**
- The container was **OOM-killed**: exit 137, `OOMKilled=true`.
- It idles at ~283 MiB under a 320 MiB cap, because importing LiteLLM alone is
  ~210 MiB.
- `restart: unless-stopped` masked the kill: the restarted container reported
  exit 0.

**Decision.**
- 512 MiB cap from the measured peak (301 MiB), with `restart: "no"`.
- Locked dependencies; non-root; env allowlist; per-agent RPM budget; build once.
- An offline mock mode that runs the real LiteLLM pipeline without network.

**Alternatives.**
- *Keep the restart policy:* hides the failure. This was rejected explicitly by the
  operator.
- *Trim LiteLLM:* it is the single model interface required by ADR-0001, so the
  footprint is accepted and the cap is sized to it.

## 4. A2A service authentication: PyJWT, not a hand-rolled check

**Problem.**
- A static shared bearer key, compared non-constant-time.
- No audience or skill binding, no expiry, no replay protection.
- The client sent the key to whatever origin the Agent Card advertised.

**Decision.**
- Per-call HS256 JWTs, verified for algorithm allowlist, signature, iss, aud,
  exp/nbf/iat, max lifetime, skill scope and jti replay.
- Card identity and origin are pinned before any credential is sent.
- PyJWT is pinned `>=2.10,<3`; 2.15.1 is locked.

**Alternatives.**
- *mTLS:* stronger, but it is certificate infrastructure out of scope locally.
- *OAuth client-credentials with an IdP:* the production target; the verification
  rules carry over unchanged.
- *Hand-written HMAC tokens:* reinvents a vetted library.

**Failure behaviour.**
- Every check fails closed: 401, or 403 for scope; the cache being full returns 503.
- A weak secret fails at startup.

**Measured by.** 22 tests, including forged tokens sent over real TCP.
