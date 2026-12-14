# 6. JWT authentication (A2A). Status: implemented; no IdP, key rotation or mTLS

**Problem.** The A2A agents originally accepted a static bearer key (or none),
and the client sent its credential to whatever URL a card advertised, so a
spoofed card could harvest it.

## Source

- `a2a/auth.py`:
  - `mint_token(secret, issuer, audience, skill, ttl_s)`;
  - `TokenVerifier(secret, issuer, audience, required_scope, leeway_s, replay_cache)`
    with `verify(token)`;
  - `validate_secret` (at least 32 bytes);
  - `audience_for(role)`.
- `a2a/agent_server.py::_AuthMiddleware`: JWT > static key > open (dev only).
  It fails with 401/403 and never echoes the credential.
- `a2a/client.py::_check_card` (identity and origin pinning) and
  `_auth_headers()` (a fresh token per attempt).

## Real token and verification (`examples.json`)

**Claims** (HS256):

```json
{"iss": "opspilot-orchestrator", "sub": "opspilot-orchestrator",
 "aud": "opspilot-telemetry-specialist", "scope": "analyze_telemetry",
 "iat": 1797212801, "nbf": 1797212801, "exp": 1797212861, "jti": "<random 128-bit>"}
```

| Presented | Result |
|---|---|
| Valid token, first use | accepted (claims `aud, exp, iat, iss, jti, nbf, scope, sub`) |
| Same token at a second replica | **401 token replayed (jti already used)** |
| Audience of the dependency agent | **401 wrong audience** |
| Scope `analyze_dependencies` | **403 scope does not grant skill 'analyze_telemetry'** |
| Signed with another secret | **401 bad signature** |

## Internal working

PyJWT verifies the signature, `exp`, `nbf`, `iat`, `iss` and `aud`, with 5 s
leeway. Then the code checks:
- the scope contains the skill;
- `exp − iat ≤ 300 s`;
- the jti has not been seen (replay store).

The client mints a new token per attempt (including the cancel request; see
walkthrough 12), so retries never trip replay protection.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| Algorithm | HS256 (shared secret) | Architecture (security) hyperparameter |
| `jwt_ttl_seconds` | 60 (max 300) | Operational (security) configuration |
| `jwt_leeway_seconds` | 5 | Operational configuration |
| `OPSPILOT_A2A__JWT_SECRET` | ≥32 bytes, from env only | Operational configuration (secret) |

## Design decisions and alternatives

- **HS256 shared secret** is adequate for one trust domain on one host.
  **Alternatives:** RS256/EdDSA with a JWKS endpoint (agents need no signing
  secret), an IdP such as Keycloak or OAuth client-credentials, or mTLS (a
  service mesh). These are the production path; **deferred** because they add
  infrastructure with no benefit on one laptop.
- **Audience = agent identity, scope = skill.** A token for one agent or skill is
  useless at another (tested).

## Edge cases

- Clock skew → leeway.
- Missing header → 401 "missing bearer credential".
- Store unavailable → **503 (fail closed)**, never "accept".

## Evaluation

`tests/test_a2a_auth.py`: 16 tests (forgery, expiry, audience, scope, lifetime
cap, replay, cross-replica replay, the 8-process race, capacity, store failure).
`tests/test_a2a_cancel_trace.py` covers cancel with JWT. All of them run in
`make security-check`.

## Interview Q&A

- **Why short TTL *and* jti?** The TTL bounds how long a stolen token can be
  used. The jti makes it single-use within that window.
- **What breaks with key rotation?** Everything, at once: there is one secret.
  Use a `kid` header with two active keys (or JWKS) to rotate without downtime.
