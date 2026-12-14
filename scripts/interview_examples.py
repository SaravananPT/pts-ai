"""Generate the REAL inputs / intermediate / final outputs quoted by the
interview walkthroughs (docs/interview/). Deterministic, offline, $0: no LLM.

    uv run python scripts/interview_examples.py   # writes docs/interview/examples.json

Every example is produced by running the actual project code on actual dev
cases, so a walkthrough can never drift from what the code does: regenerate and
diff after any change.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "interview" / "examples.json"
sys.path.insert(0, str(ROOT / "tests"))  # reuse the offline A2A test harness


def _gate_and_router() -> dict[str, Any]:
    from opspilot_ai.architectures.investigation_core import collect_initial_evidence
    from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
    from opspilot_ai.evaluation.split_catalog import build_split
    from opspilot_ai.guardrails.evidence_validation import assess_evidence, validate_claim
    from opspilot_ai.routing.evidence_router import decide_route, root_candidates
    from opspilot_ai.schemas.incident import Incident
    from opspilot_ai.tools.topology import default_topology

    topo = default_topology()
    cases = {c.id: c for c in build_split("dev")}
    out: dict[str, Any] = {}

    async def one(cid: str) -> dict[str, Any]:
        case = cases[cid]
        tel = FixtureTelemetry(case)
        metrics, logs, evidence, _ = await collect_initial_evidence(tel, topo, with_ids=True)
        a = assess_evidence(evidence, topo.names())
        probe = None
        if a.system_state != "healthy":
            probe = await V1PlusLogRules(tel, topo).investigate(
                Incident(incident_id=cid, description=case.symptom_description())
            )
        exp = case.expected_root_cause
        claims = {}
        if not case.expected_healthy:
            v = validate_claim(exp.service, exp.fault_type, a)
            claims["true_claim"] = {
                "claim": f"{exp.service}/{exp.fault_type}",
                "passed": v.passed,
                "corroborated": v.fault_corroborated,
                "confidence_cap": v.confidence_cap(),
                "reasons": v.reasons,
            }
        wrong = "api-gateway" if exp.service != "api-gateway" else "order-service"
        w = validate_claim(wrong, "error", a)
        claims["wrong_claim"] = {
            "claim": f"{wrong}/error",
            "passed": w.passed,
            "confidence_cap": w.confidence_cap(),
            "reasons": w.reasons,
        }
        d = decide_route(a, probe)
        top = probe.top_hypothesis if probe else None
        return {
            "family": case.incident_class,
            "ground_truth": "healthy"
            if case.expected_healthy
            else f"{exp.service}/{exp.fault_type}",
            "raw_input": {
                "symptom": case.symptom_description(),
                "metrics_block": metrics,
                "logs_block": logs[:600],
            },
            "intermediate_assessment": a.render(),
            "system_state": a.system_state,
            "contradictions": a.contradictions,
            "root_candidates": root_candidates(a),
            "probe_v1plus": (
                {"service": top.service, "fault": top.fault_type, "confidence": top.confidence}
                if top
                else None
            ),
            "claims": claims,
            "route": {"tier": d.tier, "reason": d.reason},
        }

    async def run() -> None:
        # healthy, known incident, healthy-noisy, conflicting, multi-cause, unseen
        for cid in (
            "p15-dev-001",
            "p15-dev-018",
            "p15-dev-009",
            "p15-dev-041",
            "p15-dev-037",
            "p15-dev-029",
        ):
            out[cid] = await one(cid)

    asyncio.run(run())
    return out


def _calibration() -> dict[str, Any]:
    rows = [
        json.loads(x)
        for x in (ROOT / "benchmarks/dev_live/outcomes.jsonl").read_text().splitlines()
        if x.strip()
    ]
    out: dict[str, Any] = {}
    for arch in sorted({r["architecture"] for r in rows}):
        pts = [
            (r["predicted_confidence"], r["status"] == "correct")
            for r in rows
            if r["architecture"] == arch and r.get("predicted_service")
        ]
        bins: dict[str, list[int]] = {}
        for conf, ok in pts:
            lo = min(int(conf * 5), 4) / 5
            key = f"[{lo:.1f},{lo + 0.2:.1f})"
            b = bins.setdefault(key, [0, 0])
            b[0] += 1
            b[1] += int(ok)
        out[arch] = {
            "answered": len(pts),
            "bins": {
                k: {"n": n, "accuracy": round(c / n, 3)} for k, (n, c) in sorted(bins.items())
            },
        }
    return out


def _jwt_and_replay() -> dict[str, Any]:
    import jwt as pyjwt

    from opspilot_ai.a2a.auth import (
        A2AAuthError,
        SqliteReplayCache,
        TokenVerifier,
        audience_for,
        mint_token,
    )

    secret = "example-secret-" + "x" * 32  # illustration only
    aud = audience_for("telemetry")
    tok = mint_token(
        secret, issuer="opspilot-orchestrator", audience=aud, skill="analyze_telemetry"
    )
    claims = pyjwt.decode(tok, options={"verify_signature": False})
    with tempfile.TemporaryDirectory() as d:
        store = SqliteReplayCache(Path(d) / "replay.db")
        v1 = TokenVerifier(
            secret,
            issuer="opspilot-orchestrator",
            audience=aud,
            required_scope="analyze_telemetry",
            replay_cache=store,
        )
        v2 = TokenVerifier(
            secret,
            issuer="opspilot-orchestrator",
            audience=aud,
            required_scope="analyze_telemetry",
            replay_cache=store,
        )
        first = sorted(v1.verify(tok))
        results: dict[str, Any] = {"first_verify_claims": first}
        for label, fn in {
            "same token, second replica": lambda: v2.verify(tok),
            "wrong audience": lambda: v1.verify(
                mint_token(
                    secret,
                    issuer="opspilot-orchestrator",
                    audience=audience_for("dependency"),
                    skill="analyze_telemetry",
                )
            ),
            "wrong skill": lambda: v1.verify(
                mint_token(
                    secret,
                    issuer="opspilot-orchestrator",
                    audience=aud,
                    skill="analyze_dependencies",
                )
            ),
            "wrong secret": lambda: v1.verify(
                mint_token(
                    "other-" + "y" * 40,
                    issuer="opspilot-orchestrator",
                    audience=aud,
                    skill="analyze_telemetry",
                )
            ),
        }.items():
            try:
                fn()
                results[label] = "ACCEPTED"
            except A2AAuthError as e:
                results[label] = f"{e.status} {e.reason}"
    return {
        "token_header_payload": {k: claims[k] for k in sorted(claims) if k != "jti"}
        | {"jti": "<random 128-bit>"},
        "verification": results,
    }


def _workflow_and_limits() -> dict[str, Any]:
    from opspilot_ai.api.limits import TokenBucketLimiter
    from opspilot_ai.remediation.workflow import RemediationWorkflow, WorkflowError
    from test_remediation_workflow import ACTION, _Exec, _Verifier  # offline fakes

    with tempfile.TemporaryDirectory() as d:
        ex = _Exec()
        wf = RemediationWorkflow(
            Path(d) / "wf.db",
            executor=ex,
            verifier=_Verifier(),
            watch_services=["payment-service", "order-service"],
        )
        p1, created1 = wf.propose(
            incident_id="INC-7",
            action=ACTION,
            diagnosis={},
            proposed_by="operator",
            idempotency_key="key-7",
        )
        p2, created2 = wf.propose(
            incident_id="INC-7",
            action=ACTION,
            diagnosis={},
            proposed_by="operator",
            idempotency_key="key-7",
        )
        try:
            wf.decide(p1.proposal_id, approve=True, approver="operator")
            sod = "ACCEPTED"
        except WorkflowError as e:
            sod = f"{e.status} {e}"
        wf.decide(p1.proposal_id, approve=True, approver="approver", note="confirmed")
        done = asyncio.run(wf.execute(p1.proposal_id, actor="approver"))
        again = asyncio.run(wf.execute(p1.proposal_id, actor="approver"))
        trail = [
            {k: e[k] for k in ("actor", "event", "detail")} for e in wf.audit_trail(p1.proposal_id)
        ]
        wf_out = {
            "idempotency": {
                "first_created": created1,
                "retry_created": created2,
                "same_proposal": p1.proposal_id == p2.proposal_id,
            },
            "proposer_self_approval": sod,
            "final_state": done.state,
            "verification": (done.result or {}).get("verification", {}).get("outcome"),
            "retry_after_success": {"replayed": again.replayed, "executor_calls": len(ex.calls)},
            "audit_trail": trail,
        }

    class Clock:
        t = 0.0

        def __call__(self) -> float:
            return self.t

    clk = Clock()
    lim = TokenBucketLimiter(60, 3, clock=clk)
    seq = [lim.try_acquire("role:operator") for _ in range(5)]
    clk.t = 2.0
    after = lim.try_acquire("role:operator")
    return {
        "workflow": wf_out,
        "rate_limiter_60rpm_burst3": {
            "5 immediate requests": [
                f"{'allow' if ok else f'429 Retry-After {ra}s'}" for ok, ra in seq
            ],
            "after 2 s": "allow" if after[0] else f"429 Retry-After {after[1]}s",
        },
    }


def _mcp() -> dict[str, Any]:
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
    from opspilot_ai.evaluation.split_catalog import build_split
    from opspilot_ai.mcp_server import build_mcp_server
    from opspilot_ai.tools.mcp_telemetry import mcp_telemetry

    case = {c.id: c for c in build_split("dev")}["p15-dev-018"]

    async def run() -> dict[str, Any]:
        async with mcp_telemetry(build_mcp_server(telemetry=FixtureTelemetry(case))) as src:
            tools = await src.discover()
            m = await src.fetch_metrics("payment-service")
            logs = await src.fetch_logs("payment-service", 3)
            return {
                "discovered_tools": sorted(tools),
                "fetch_metrics(payment-service)": m.model_dump(),
                "fetch_logs(payment-service, 3)": logs,
                "stats": {k: {"calls": s.calls, "errors": s.errors} for k, s in src.stats.items()},
            }

    try:
        return asyncio.run(run())
    except Exception as exc:  # report, don't hide
        return {"error": f"{type(exc).__name__}: {exc}"}


def _a2a_spans() -> dict[str, Any]:
    from opspilot_ai.a2a.client import A2ASpecialistClient
    from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY
    from opspilot_ai.architectures.v5_a2a import V5A2ADistributed
    from opspilot_ai.schemas.incident import Incident
    from opspilot_ai.tools.topology import default_topology
    from test_a2a_cancel_trace import _Recording, _serve  # offline servers on real ports
    from test_a2a_integration import FakeModel, FakeTelemetry, OrchestratorFakeInvoker

    with (
        _serve(ROLE_TELEMETRY, _Recording(0.3)) as t,
        _serve(ROLE_DEPENDENCY, _Recording(0.3)) as d,
    ):
        v5 = V5A2ADistributed(
            FakeModel(),
            FakeTelemetry(),
            default_topology(),
            telemetry_client=A2ASpecialistClient(t),
            dependency_client=A2ASpecialistClient(d),
            strong_model=FakeModel(),
            invoker=OrchestratorFakeInvoker(),
        )
        diag = asyncio.run(
            v5.investigate(Incident(incident_id="INC-42", description="checkout failing"))
        )
    spans = [
        {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items() if k != "start"}
        for s in diag.spans
    ]
    return {
        "note": "scripted fake model with 0.3 s 'inference' per specialist; real servers + ports",
        "spans": spans,
        "a2a_timing": {k: round(v, 4) for k, v in diag.a2a_timing.items()},
        "legacy_a2a_overhead_s": round(diag.a2a_overhead_s, 4),
    }


def _console() -> dict[str, Any]:
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from opspilot_ai.api.app import create_app
    from opspilot_ai.config.settings import Settings

    with tempfile.TemporaryDirectory() as d:
        s = Settings(
            api_key=SecretStr("op"),
            remediation_db=str(Path(d) / "c.db"),
            benchmarks_dir=str(ROOT / "benchmarks"),
        )
        c = TestClient(create_app(s))
        h = {"X-API-Key": "op"}
        topo = c.get("/topology?fixture_case=p15-dev-018", headers=h).json()
        r = c.post(
            "/diagnose",
            headers=h | {"X-Request-ID": "demo-req-1"},
            json={
                "incident_id": "INC-demo",
                "description": "checkout failing",
                "architecture": "v1_log_rules",
                "fixture_case": "p15-dev-018",
            },
        )
        diag = r.json()
        hist = c.get("/history", headers=h).json()
        nokey = c.get("/history").status_code
    return {
        "GET /topology?fixture_case=p15-dev-018": topo,
        "POST /diagnose (v1_log_rules, replay)": {
            "status": r.status_code,
            "X-Request-ID": r.headers.get("X-Request-ID"),
            "architecture": diag["architecture"],
            "hypotheses": diag["hypotheses"],
            "llm_calls": diag["llm_calls"],
            "evidence_sources": [e["source"] for e in diag["evidence"]],
        },
        "GET /history[0]": {
            k: hist[0][k] for k in ("request_id", "mode", "architecture", "service", "fault_type")
        },
        "GET /history without key": nokey,
    }


def main() -> int:
    t0 = time.perf_counter()
    examples = {
        "generated_by": "uv run python scripts/interview_examples.py",
        "evidence_gate_and_router": _gate_and_router(),
        "confidence_calibration_live_dev": _calibration(),
        "jwt_and_replay": _jwt_and_replay(),
        "workflow_idempotency_rate_limit": _workflow_and_limits(),
        "mcp": _mcp(),
        "a2a_tracing": _a2a_spans(),
        "console_api": _console(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(examples, indent=2, default=str) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)} in {time.perf_counter() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
