"""Phase 15 (G9): A2A service authentication — positive and NEGATIVE tests.

Two layers:
* unit tests of ``a2a/auth.py`` (every rejection rule, deterministic clock);
* real-TCP tests: a real uvicorn A2A server with JWT required, driven by raw HTTP
  (so forged tokens reach the server exactly as an attacker would send them) and
  by the real client (origin pinning, identity check, per-call tokens).
Every security control must FAIL CLOSED; no test needs a network or API key.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt
import pytest

from opspilot_ai.a2a.auth import (
    MAX_TOKEN_LIFETIME_S,
    A2AAuthError,
    ReplayCache,
    TokenVerifier,
    audience_for,
    mint_token,
    validate_secret,
)
from opspilot_ai.a2a.client import A2ASpecialistClient
from opspilot_ai.a2a.errors import A2AError, A2AProtocolError
from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY
from test_a2a_integration import _req, serving  # sibling test module (rootdir import mode)

SECRET = "s" * 32  # test-only; real secrets come from OPSPILOT_A2A__JWT_SECRET
OTHER = "o" * 32
ISS = "opspilot-orchestrator"
AUD = audience_for(ROLE_TELEMETRY)
SKILL = "analyze_telemetry"
NOW = float(int(time.time()))  # PyJWT validates exp/nbf/iat against the real clock


def _verifier(**kw: Any) -> TokenVerifier:
    return TokenVerifier(SECRET, issuer=ISS, audience=AUD, required_scope=SKILL, **kw)


def _claims(**over: Any) -> dict[str, Any]:
    c: dict[str, Any] = {
        "iss": ISS,
        "aud": AUD,
        "iat": int(NOW),
        "nbf": int(NOW),
        "exp": int(NOW) + 60,
        "jti": "j-1",
        "scope": SKILL,
    }
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


def _forge(claims: dict[str, Any], key: str = SECRET, alg: str = "HS256") -> str:
    return jwt.encode(claims, key, algorithm=alg)


# --- unit: happy path ---------------------------------------------------------
def test_valid_token_verifies() -> None:
    tok = mint_token(SECRET, issuer=ISS, audience=AUD, skill=SKILL, now=NOW)
    assert _verifier().verify(tok, now=NOW)["aud"] == AUD


# --- unit: every rejection rule -----------------------------------------------
@pytest.mark.parametrize(
    ("token_factory", "reason"),
    [
        (lambda: _forge(_claims(), key=OTHER), "bad signature"),
        (lambda: _forge(_claims(iss="evil")), "wrong issuer"),
        (lambda: _forge(_claims(aud=audience_for(ROLE_DEPENDENCY))), "wrong audience"),
        (lambda: _forge(_claims(exp=int(NOW) - 60, iat=int(NOW) - 120)), "token expired"),
        (lambda: _forge(_claims(nbf=int(NOW) + 120)), "not yet valid"),
        (lambda: _forge(_claims(jti=None)), "missing claim 'jti'"),
        (lambda: _forge(_claims(exp=None)), "missing claim 'exp'"),
        (lambda: _forge(_claims(scope=None)), "missing claim 'scope'"),
        (lambda: _forge(_claims(exp=int(NOW) + MAX_TOKEN_LIFETIME_S + 60)), "lifetime"),
        (lambda: _forge(_claims(), key=SECRET * 2, alg="HS512"), "not allowed"),
        (lambda: jwt.encode(_claims(), None, algorithm="none"), "not allowed"),
        (lambda: "not.a.jwt", "malformed"),
    ],
)
def test_rejections(token_factory: Any, reason: str) -> None:
    with pytest.raises(A2AAuthError) as exc:
        _verifier().verify(token_factory(), now=NOW)
    assert reason in exc.value.reason
    assert exc.value.status == 401


def test_wrong_skill_scope_is_forbidden_not_unauthenticated() -> None:
    tok = _forge(_claims(scope="analyze_dependencies"))
    with pytest.raises(A2AAuthError) as exc:
        _verifier().verify(tok, now=NOW)
    assert exc.value.status == 403


def test_replayed_token_is_rejected() -> None:
    v = _verifier()
    tok = _forge(_claims())
    v.verify(tok, now=NOW)
    with pytest.raises(A2AAuthError, match="replayed"):
        v.verify(tok, now=NOW)


def test_replay_cache_fails_closed_when_full() -> None:
    cache = ReplayCache(max_entries=1)
    cache.check_and_store("a", NOW + 60, NOW)
    with pytest.raises(A2AAuthError) as exc:
        cache.check_and_store("b", NOW + 60, NOW)
    assert exc.value.status == 503
    cache.check_and_store("c", NOW + 60, NOW + 120)  # 'a' expired -> room again


def test_weak_secret_refused_at_startup() -> None:
    with pytest.raises(ValueError):
        validate_secret("short")
    with pytest.raises(ValueError):
        TokenVerifier("short", issuer=ISS, audience=AUD, required_scope=SKILL)
    with pytest.raises(ValueError):
        mint_token(SECRET, issuer=ISS, audience=AUD, skill=SKILL, ttl_s=MAX_TOKEN_LIFETIME_S + 1)


# --- real TCP: server enforcement --------------------------------------------
def _post(url: str, token: str | None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.post(
        f"{url}/a2a/jsonrpc",
        json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {}},
        headers=headers,
    )


def _live_claims(**over: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {"iat": now, "nbf": now, "exp": now + 60, "jti": f"j-{time.time_ns()}"}
    base.update(over)
    return _claims(**base)


def test_server_rejects_forged_tokens_over_tcp() -> None:
    with serving(ROLE_TELEMETRY, jwt_secret=SECRET) as url:
        # Discovery stays public.
        assert httpx.get(f"{url}/.well-known/agent-card.json").status_code == 200
        cases = {
            "no header": None,
            "wrong key": _forge(_live_claims(), key=OTHER),
            "wrong audience": _forge(_live_claims(aud=audience_for(ROLE_DEPENDENCY))),
            "alg none": jwt.encode(_live_claims(), None, algorithm="none"),
            "expired": _forge(_live_claims(exp=int(time.time()) - 30, iat=int(time.time()) - 90)),
        }
        for name, token in cases.items():
            r = _post(url, token)
            assert r.status_code == 401, name
            if token:
                assert token not in r.text, f"{name}: credential echoed"
        assert _post(url, _forge(_live_claims(scope="analyze_dependencies"))).status_code == 403
        # The static legacy key is NOT accepted once JWT is configured.
        assert _post(url, "legacy-static-key").status_code == 401
        # Replay over the wire: first use passes auth (any non-401/403), second is 401.
        tok = _forge(_live_claims())
        assert _post(url, tok).status_code not in (401, 403)
        assert _post(url, tok).status_code == 401


async def test_client_mints_per_call_tokens_and_succeeds() -> None:
    with serving(ROLE_TELEMETRY, jwt_secret=SECRET) as url:
        client = A2ASpecialistClient(
            url, expected_identity=AUD, skill=SKILL, jwt_secret=SECRET, max_retries=0
        )
        for _ in range(3):  # fresh jti per call, so no false replay rejections
            result, _ = await client.send(_req(), context_id="a2a-INC-1")
            assert result.role == ROLE_TELEMETRY


async def test_client_with_wrong_secret_gets_typed_error_not_result() -> None:
    with serving(ROLE_TELEMETRY, jwt_secret=SECRET) as url:
        client = A2ASpecialistClient(
            url, expected_identity=AUD, skill=SKILL, jwt_secret=OTHER, max_retries=0
        )
        with pytest.raises(A2AError):
            await client.send(_req(), context_id="c")


async def test_client_refuses_card_advertising_another_origin() -> None:
    # The card advertises 'localhost' while we dialled 127.0.0.1: a different
    # origin. The client must refuse BEFORE sending any credential.
    with serving(ROLE_TELEMETRY, jwt_secret=SECRET, advertise_host="localhost") as url:
        client = A2ASpecialistClient(
            url, expected_identity=AUD, skill=SKILL, jwt_secret=SECRET, max_retries=0
        )
        with pytest.raises(A2AProtocolError, match="untrusted endpoint"):
            await client.send(_req(), context_id="c")


async def test_client_refuses_card_with_unexpected_identity() -> None:
    with serving(ROLE_DEPENDENCY, jwt_secret=SECRET) as url:  # wrong agent at this URL
        client = A2ASpecialistClient(
            url, expected_identity=AUD, skill=SKILL, jwt_secret=SECRET, max_retries=0
        )
        with pytest.raises(A2AProtocolError, match="identity"):
            await client.send(_req(), context_id="c")


# --- shared (cross-replica) replay protection --------------------------------
def _replay_worker(args: tuple[str, str]) -> bool:
    """Runs in a separate PROCESS: True if this process's use of the jti was accepted."""
    from opspilot_ai.a2a import auth

    path, jti = args
    try:
        auth.SqliteReplayCache(path).check_and_store(jti, time.time() + 60, time.time())
        return True
    except auth.A2AAuthError:
        return False


def test_sqlite_replay_blocks_reuse_across_instances(tmp_path: Any) -> None:
    from opspilot_ai.a2a.auth import SqliteReplayCache

    db = tmp_path / "jti.db"
    replica_a, replica_b = SqliteReplayCache(db), SqliteReplayCache(db)
    replica_a.check_and_store("j-shared", NOW + 60, NOW)
    with pytest.raises(A2AAuthError, match="replayed"):
        replica_b.check_and_store("j-shared", NOW + 60, NOW)  # other replica


def test_sqlite_replay_is_atomic_under_concurrent_processes(tmp_path: Any) -> None:
    """8 processes race to use the SAME jti: exactly one may win."""
    import multiprocessing as mp

    from opspilot_ai.a2a.auth import SqliteReplayCache

    db = str(tmp_path / "jti.db")
    SqliteReplayCache(db)  # create schema
    ctx = mp.get_context("spawn")
    with ctx.Pool(8) as pool:
        results = pool.map(_replay_worker, [(db, "j-race")] * 8)
    assert sum(results) == 1


def test_sqlite_replay_expiry_and_capacity(tmp_path: Any) -> None:
    from opspilot_ai.a2a.auth import SqliteReplayCache

    cache = SqliteReplayCache(tmp_path / "jti.db", max_entries=1)
    cache.check_and_store("a", NOW + 10, NOW)
    with pytest.raises(A2AAuthError) as exc:
        cache.check_and_store("b", NOW + 10, NOW)
    assert exc.value.status == 503  # full: fail closed
    cache.check_and_store("b", NOW + 100, NOW + 20)  # 'a' expired and purged: room again
    roomy = SqliteReplayCache(tmp_path / "jti2.db")
    roomy.check_and_store("a", NOW + 10, NOW)
    roomy.check_and_store("a", NOW + 100, NOW + 20)  # an expired jti does not block forever


def test_sqlite_replay_store_failure_fails_closed(tmp_path: Any) -> None:
    from opspilot_ai.a2a.auth import SqliteReplayCache

    cache = SqliteReplayCache(tmp_path / "jti.db")
    (tmp_path / "jti.db").unlink()
    (tmp_path / "jti.db").mkdir()  # the path is now a directory: store unusable
    with pytest.raises(A2AAuthError) as exc:
        cache.check_and_store("x", NOW + 10, NOW)
    assert exc.value.status == 503


def test_server_uses_shared_replay_store(tmp_path: Any, monkeypatch: Any) -> None:
    """Two server instances (replicas) sharing OPSPILOT_A2A__REPLAY_DB: a token
    accepted by replica A is rejected by replica B."""
    from opspilot_ai.config.settings import get_settings

    monkeypatch.setenv("OPSPILOT_A2A__REPLAY_DB", str(tmp_path / "jti.db"))
    get_settings.cache_clear()
    try:
        with (
            serving(ROLE_TELEMETRY, jwt_secret=SECRET) as a,
            serving(ROLE_TELEMETRY, jwt_secret=SECRET) as b,
        ):
            tok = _forge(_live_claims())
            assert _post(a, tok).status_code not in (401, 403)
            assert _post(b, tok).status_code == 401
    finally:
        get_settings.cache_clear()
