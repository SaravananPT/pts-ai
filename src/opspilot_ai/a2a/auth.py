"""Service-to-service authentication for the A2A specialists (Phase 15, G9).

Replaces the single static bearer key with short-lived, audience-bound JWTs
issued per call by the orchestrator and verified by each specialist. No identity
provider is built here: the orchestrator and agents share an HMAC secret from the
environment (``OPSPILOT_A2A__JWT_SECRET``). For production across trust
boundaries, swap the shared secret for an IdP (OAuth 2.0 client-credentials with
asymmetric keys / JWKS) and add mTLS; the verification rules below stay the same.

Verification rules (every one fails closed, with a reason that never contains
the token):

* **Algorithm allowlist:** only ``HS256``. ``none``, RSA/EC algorithms (key-
  confusion attacks) and other HMAC sizes are rejected before decoding.
* **Signature** with the shared secret (>= 32 bytes, enforced at startup).
* **Required claims:** ``iss``, ``aud``, ``exp``, ``nbf``, ``iat``, ``jti``, ``scope``.
* **Issuer** must equal the configured orchestrator issuer.
* **Audience** must equal this agent's identity (its Agent Card name), so a token
  minted for the telemetry agent is useless at the dependency agent.
* **Expiry / not-before** with a small leeway for clock skew, and a **maximum
  lifetime** (exp - iat <= 300 s) so a leaked long-lived token is refused.
* **Per-skill authorization:** ``scope`` must contain this agent's skill id.
* **Replay protection:** each ``jti`` is accepted once until it expires. Per
  process by default; shared across replicas on one host with
  ``OPSPILOT_A2A__REPLAY_DB`` (:class:`SqliteReplayCache`).
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

import jwt

ALGORITHM = "HS256"
ALLOWED_ALGORITHMS = (ALGORITHM,)
MIN_SECRET_BYTES = 32
MAX_TOKEN_LIFETIME_S = 300
DEFAULT_TTL_S = 60
DEFAULT_LEEWAY_S = 5
REQUIRED_CLAIMS = ("iss", "aud", "exp", "nbf", "iat", "jti", "scope")


class A2AAuthError(Exception):
    """Authentication/authorization failure. ``status`` is the HTTP status to return
    (401 = not authenticated, 403 = authenticated but not allowed)."""

    def __init__(self, reason: str, status: int = 401) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


def audience_for(role: str) -> str:
    """An agent's identity = its Agent Card name (see agent_server.build_agent_card)."""
    return f"opspilot-{role}-specialist"


def validate_secret(secret: str) -> bytes:
    key = secret.encode()
    if len(key) < MIN_SECRET_BYTES:
        raise ValueError(
            f"A2A JWT secret must be at least {MIN_SECRET_BYTES} bytes (got {len(key)})"
        )
    return key


def mint_token(
    secret: str,
    *,
    issuer: str,
    audience: str,
    skill: str,
    ttl_s: int = DEFAULT_TTL_S,
    now: float | None = None,
) -> str:
    """Issue a short-lived token for ONE call to ONE agent skill."""
    if not 0 < ttl_s <= MAX_TOKEN_LIFETIME_S:
        raise ValueError(f"ttl_s must be in (0, {MAX_TOKEN_LIFETIME_S}]")
    issued = int(now if now is not None else time.time())
    claims = {
        "iss": issuer,
        "sub": issuer,
        "aud": audience,
        "iat": issued,
        "nbf": issued,
        "exp": issued + ttl_s,
        "jti": uuid.uuid4().hex,
        "scope": skill,
    }
    return jwt.encode(claims, validate_secret(secret), algorithm=ALGORITHM)


class ReplayStore(Protocol):
    def check_and_store(self, jti: str, exp: float, now: float) -> None: ...


class ReplayCache:
    """Remembers accepted ``jti`` values until they expire. Bounded: when full of
    unexpired entries it refuses new tokens (fail closed) instead of forgetting."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._seen: dict[str, float] = {}
        self._max = max_entries
        self._lock = threading.Lock()

    def check_and_store(self, jti: str, exp: float, now: float) -> None:
        with self._lock:
            if len(self._seen) >= self._max:
                self._seen = {k: v for k, v in self._seen.items() if v > now}
            if jti in self._seen:
                raise A2AAuthError("token replayed (jti already used)")
            if len(self._seen) >= self._max:
                raise A2AAuthError("replay cache full; refusing new tokens", status=503)
            self._seen[jti] = exp


class SqliteReplayCache:
    """Replay protection SHARED by every process that opens the same file.

    The process-local :class:`ReplayCache` cannot stop a token replayed against
    a second replica of the same agent. This store makes detection atomic
    across threads and processes: the ``INSERT`` on the ``jti`` primary key
    either succeeds (first use) or raises ``IntegrityError`` (replay). There is
    no check-then-write race. It reuses SQLite, which the project already depends
    on for incident memory, so no new infrastructure is added.

    Scope: replicas that share a filesystem (one host, or a shared volume).
    Replicas on different hosts need a networked store; that is documented, not
    built.
    """

    def __init__(self, path: Path | str, *, max_entries: int = 100_000) -> None:
        self._path = str(path)
        self._max = max_entries
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS a2a_jti (jti TEXT PRIMARY KEY, exp REAL NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS a2a_jti_exp ON a2a_jti(exp)")

    def _connect(self) -> sqlite3.Connection:
        # A connection per call keeps this safe across threads; busy_timeout makes
        # concurrent writers wait for the lock instead of failing.
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def check_and_store(self, jti: str, exp: float, now: float) -> None:
        try:
            db = self._connect()
        except sqlite3.Error as exc:
            raise A2AAuthError("replay store unavailable", status=503) from exc
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM a2a_jti WHERE exp <= ?", (now,))
            (count,) = db.execute("SELECT COUNT(*) FROM a2a_jti").fetchone()
            if count >= self._max:
                db.execute("ROLLBACK")
                raise A2AAuthError("replay cache full; refusing new tokens", status=503)
            try:
                db.execute("INSERT INTO a2a_jti (jti, exp) VALUES (?, ?)", (jti, exp))
            except sqlite3.IntegrityError as exc:
                db.execute("ROLLBACK")
                raise A2AAuthError("token replayed (jti already used)") from exc
            db.execute("COMMIT")
        except sqlite3.Error as exc:
            # Lock timeout or disk error: fail CLOSED (deny), never skip the check.
            raise A2AAuthError("replay store unavailable", status=503) from exc
        finally:
            db.close()


class TokenVerifier:
    def __init__(
        self,
        secret: str,
        *,
        issuer: str,
        audience: str,
        required_scope: str,
        leeway_s: int = DEFAULT_LEEWAY_S,
        replay_cache: ReplayStore | None = None,
    ) -> None:
        self._key = validate_secret(secret)
        self._issuer = issuer
        self._audience = audience
        self._scope = required_scope
        self._leeway = leeway_s
        self._replay = replay_cache or ReplayCache()

    def verify(self, token: str, *, now: float | None = None) -> dict[str, Any]:
        """Return the verified claims or raise :class:`A2AAuthError`.

        Time claims (exp/nbf/iat) are checked by PyJWT against the real clock with
        ``leeway``; ``now`` only drives replay-cache expiry (for tests)."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise A2AAuthError("malformed token") from exc
        if header.get("alg") not in ALLOWED_ALGORITHMS:
            raise A2AAuthError(f"algorithm {header.get('alg')!r} not allowed")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._key,
                algorithms=list(ALLOWED_ALGORITHMS),
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except jwt.ExpiredSignatureError as exc:
            raise A2AAuthError("token expired") from exc
        except jwt.ImmatureSignatureError as exc:
            raise A2AAuthError("token not yet valid") from exc
        except jwt.InvalidAudienceError as exc:
            raise A2AAuthError("wrong audience") from exc
        except jwt.InvalidIssuerError as exc:
            raise A2AAuthError("wrong issuer") from exc
        except jwt.MissingRequiredClaimError as exc:
            raise A2AAuthError(f"missing claim {exc.claim!r}") from exc
        except jwt.InvalidSignatureError as exc:
            raise A2AAuthError("bad signature") from exc
        except jwt.PyJWTError as exc:
            raise A2AAuthError(f"invalid token ({type(exc).__name__})") from exc

        if int(claims["exp"]) - int(claims["iat"]) > MAX_TOKEN_LIFETIME_S:
            raise A2AAuthError("token lifetime exceeds maximum")
        scopes = str(claims["scope"]).split()
        if self._scope not in scopes:
            raise A2AAuthError(f"scope does not grant skill {self._scope!r}", status=403)
        current = now if now is not None else time.time()
        self._replay.check_and_store(str(claims["jti"]), float(claims["exp"]), current)
        return claims
