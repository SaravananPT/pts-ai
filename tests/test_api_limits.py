"""Phase 15: API rate limiting, concurrency cap and size limits (offline)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from opspilot_ai.api.app import create_app
from opspilot_ai.api.limits import ConcurrencyGate, TokenBucketLimiter
from opspilot_ai.config.settings import Settings
from opspilot_ai.schemas.incident import Diagnosis, Incident
from test_remediation_workflow import APPROVER, BODY, OP, _Stub, _wf


class _Clock:
    t = 0.0

    def __call__(self) -> float:
        return self.t


def test_token_bucket_burst_refill_and_retry_after() -> None:
    clock = _Clock()
    lim = TokenBucketLimiter(60, 3, clock=clock)  # 1 token/s, burst 3
    assert [lim.try_acquire("a")[0] for _ in range(3)] == [True, True, True]
    ok, retry = lim.try_acquire("a")
    assert not ok and retry == 1
    assert lim.try_acquire("b")[0]  # identities are isolated
    clock.t = 1.0
    assert lim.try_acquire("a")[0]  # refilled exactly one token


def test_concurrency_gate() -> None:
    g = ConcurrencyGate(2)
    assert g.try_enter() and g.try_enter() and not g.try_enter()
    g.leave()
    assert g.try_enter()


def _app(tmp: Path, **kw: object) -> object:
    settings = Settings(
        api_key=SecretStr("op-key"), approver_api_key=SecretStr("approver-key"), **kw
    )
    return create_app(settings, architecture_builder=lambda _n: _Stub(), workflow=_wf(tmp))


def test_legitimate_traffic_passes_then_429_with_retry_after(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path, api_rate_per_minute=60, api_burst=5))  # type: ignore[arg-type]
    codes = [c.post("/diagnose", json=BODY, headers=OP).status_code for _ in range(5)]
    assert codes == [200] * 5  # within burst: no false rejections
    r = c.post("/diagnose", json=BODY, headers=OP)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert "X-Request-ID" in r.headers  # still traced
    # Another identity is unaffected; health/metrics are never limited.
    assert c.get("/remediation/proposals/none", headers=APPROVER).status_code == 404
    assert all(c.get("/health").status_code == 200 for _ in range(20))
    assert 'route="rate_limited",status="429"' in c.get("/metrics").text


def test_unknown_keys_cannot_mint_fresh_buckets(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path, api_rate_per_minute=60, api_burst=2))  # type: ignore[arg-type]
    codes = [
        c.post("/diagnose", json=BODY, headers={"X-API-Key": f"rand-{i}"}).status_code
        for i in range(4)
    ]
    assert codes[:2] == [401, 401] and codes[2:] == [429, 429]  # same client bucket


def test_body_size_and_chunked_bodies(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path, api_max_body_bytes=1024))  # type: ignore[arg-type]
    big = {**BODY, "description": "x" * 5000}
    assert c.post("/diagnose", json=big, headers=OP).status_code == 413

    def chunks():  # type: ignore[no-untyped-def]
        yield b'{"incident_id":"i","description":"d"}'

    r = c.post("/diagnose", content=chunks(), headers=OP | {"Content-Type": "application/json"})
    assert r.status_code == 411


class _Slow:
    name = "slow"

    async def investigate(self, incident: Incident) -> Diagnosis:
        await asyncio.sleep(0.3)
        return Diagnosis(incident_id=incident.incident_id, architecture="slow")


async def test_concurrent_diagnoses_capped(tmp_path: Path) -> None:
    settings = Settings(api_key=SecretStr("op-key"), api_max_concurrent_diagnoses=2, api_burst=50)
    app = create_app(settings, architecture_builder=lambda _n: _Slow(), workflow=_wf(tmp_path))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        rs = await asyncio.gather(*(c.post("/diagnose", json=BODY, headers=OP) for _ in range(5)))
    codes = sorted(r.status_code for r in rs)
    assert codes == [200, 200, 429, 429, 429]
    # After they finish, capacity is released.
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.post("/diagnose", json=BODY, headers=OP)).status_code == 200
