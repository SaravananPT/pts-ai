"""Backend support for the operations console (Phase 15).

* :class:`DiagnosisHistory`: a durable incident/diagnosis history (SQLite, the
  same file as the remediation workflow, separate table). Every diagnosis the
  API produces is recorded with its request id, so the console's history, the
  logs and the Prometheus metrics refer to the same events.
* :func:`benchmark_summary`: read-only view over COMMITTED benchmark files.
  Result categories are kept separate and labelled (deterministic, retrospective
  replay, live real-LLM, offline system measurements) and never merged into one
  number, as the evaluation rules require. A missing file is reported as missing.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opspilot_ai.schemas.incident import Diagnosis

_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnoses (
    record_id    TEXT PRIMARY KEY,
    at           TEXT NOT NULL,
    request_id   TEXT,
    incident_id  TEXT NOT NULL,
    architecture TEXT NOT NULL,
    mode         TEXT NOT NULL,
    verdict      TEXT,
    service      TEXT,
    fault_type   TEXT,
    confidence   REAL,
    status       TEXT,
    llm_calls    INTEGER,
    tokens       INTEGER,
    cost_usd     REAL,
    latency_s    REAL,
    diagnosis_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS diagnoses_at ON diagnoses(at);
"""


def _summary(r: sqlite3.Row) -> dict[str, Any]:
    # sqlite3.Row iterates VALUES, so .keys() is required here.
    return {k: r[k] for k in r.keys() if k != "diagnosis_json"}  # noqa: SIM118


class DiagnosisHistory:
    def __init__(self, db_path: Path | str) -> None:
        self._path = str(db_path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    def record(self, d: Diagnosis, *, request_id: str | None, mode: str) -> str:
        rid = uuid.uuid4().hex
        top = d.top_hypothesis
        with self._db() as db:
            db.execute(
                "INSERT INTO diagnoses VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    datetime.now(UTC).isoformat(),
                    request_id,
                    d.incident_id,
                    d.architecture,
                    mode,
                    d.verdict.value if d.verdict else None,
                    top.service if top else None,
                    top.fault_type if top else None,
                    top.confidence if top else None,
                    d.status.value,
                    d.llm_calls,
                    d.tokens,
                    d.cost_usd,
                    d.latency_s,
                    d.model_dump_json(),
                ),
            )
        return rid

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM diagnoses ORDER BY at DESC LIMIT ?", (max(1, min(limit, 200)),)
            ).fetchall()
        return [_summary(r) for r in rows]

    def get(self, record_id: str) -> dict[str, Any] | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM diagnoses WHERE record_id=?", (record_id,)).fetchone()
        if r is None:
            return None
        out = _summary(r)
        out["diagnosis"] = json.loads(r["diagnosis_json"])
        return out


_SUMMARY_KEYS = (
    "accuracy",
    "accuracy_ci",
    "false_positives",
    "healthy_count",
    "coverage",
    "known_accuracy",
    "unseen_accuracy",
    "evidence_correctness",
    "ece",
    "brier",
    "unsafe_remediations_v2",
    "mean_latency_ms",
    "mean_llm_calls",
    "mean_tokens",
    "total_cost_usd",
)


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pick(d: dict[str, Any]) -> dict[str, Any]:
    return {k: d.get(k) for k in _SUMMARY_KEYS if k in d}


def benchmark_summary(root: Path) -> dict[str, Any]:
    p15 = root / "phase15"
    out: dict[str, Any] = {"missing": []}

    offline = _load(p15 / "offline_eval.json")
    if offline:
        out["deterministic"] = {
            "kind": "deterministic, $0, reproducible (CI-gated)",
            "rows": [
                {"split": k.split("/")[0], "architecture": k.split("/")[1], **_pick(v)}
                for k, v in offline.get("deterministic_baselines", {}).items()
            ],
        }
        out["retrospective"] = {
            "kind": "RETROSPECTIVE: frozen historical live outputs re-scored with the "
            "evidence gate applied post hoc (not a new live run)",
            "rows": [
                {"architecture": a, "before": v.get("before"), "after_gate": v.get("after_gate")}
                for a, v in offline.get("historical_replay", {}).items()
            ],
        }
    else:
        out["missing"].append("phase15/offline_eval.json")

    routing = _load(p15 / "routing_eval.json")
    if routing:
        out["routing"] = {
            "kind": "deterministic offline routing evaluation (no LLM calls)",
            "splits": {
                s: {k: v for k, v in d.items() if k != "errors"}
                for s, d in routing.get("splits", {}).items()
            },
        }
    else:
        out["missing"].append("phase15/routing_eval.json")

    live: list[dict[str, Any]] = []
    pilot = _load(root / "pilot_p15" / "report.json")
    if pilot:
        for arch, v in pilot.get("architectures", {}).items():
            live.append(
                {
                    "run": "pilot (10 dev cases, n=10, not conclusive)",
                    "architecture": arch,
                    "cases": len(v.get("cells", [])),
                    **_pick(v.get("summary", {})),
                }
            )
    else:
        out["missing"].append("pilot_p15/report.json")
    dev_live = _load(root / "dev_live" / "report.json")
    if dev_live:
        for arch, v in dev_live.get("architectures", {}).items():
            live.append(
                {
                    "run": "dev-split live batch (resumable; may be partial)",
                    "architecture": arch,
                    "cases": v.get("completed_cases"),
                    "attempted_cases": v.get("attempted_cases"),
                    "end_to_end_success": v.get("end_to_end_success"),
                    "first_attempt_end_to_end_success": v.get("first_attempt_end_to_end_success"),
                    "operational_failure_rate_per_run": v.get("operational_failure_rate_per_run"),
                    "operational_failures_open": v.get("operational_failures_open"),
                    "p50_latency_s": v.get("p50_latency_s"),
                    "p95_latency_s": v.get("p95_latency_s"),
                    **_pick(v.get("summary", {})),
                }
            )
        out["live_ledger"] = dev_live.get("ledger")
    else:
        out["missing"].append("dev_live/report.json")
    out["live"] = {"kind": "LIVE real-LLM (Gemini free tier)", "rows": live}

    for name in ("a2a_latency_breakdown", "mcp_eval", "retrieval_eval", "a2a_soak"):
        data = _load(p15 / f"{name}.json")
        if data is None:
            out["missing"].append(f"phase15/{name}.json")
        else:
            out[name] = data
    return out


# id -> (family, description, uses_llm). Descriptions say what the architecture
# IS; measured quality lives in the benchmark endpoint, never in this text.
ARCHITECTURE_CATALOG: dict[str, tuple[str, str, bool]] = {
    "v1": ("deterministic", "Rule-based metrics triage (no LLM)", False),
    "v1_log_rules": ("deterministic", "V1 + log-signature rules (V1+, no LLM)", False),
    "llm_single": ("single-LLM", "One structured LLM call over the evidence", True),
    "v2": ("single agent", "Single LangChain agent with tools", True),
    "v3": ("sequential multi-agent", "Telemetry -> dependency -> RCA agents in sequence", True),
    "v4": (
        "parallel multi-agent",
        "LangGraph parallel specialists + RCA + critic (historical)",
        True,
    ),
    "v4e": ("parallel multi-agent", "V4 with evidence gate + explicit verdicts", True),
    "v5": ("distributed (A2A)", "V4 with specialists as remote A2A agents (historical)", True),
    "v5e": ("distributed (A2A)", "V5 with evidence gate + explicit verdicts", True),
    "router": ("router", "Historical adaptive router (V1 probe -> LLM tiers)", True),
    "router4": ("router", "Historical router escalating to V4", True),
    "router_multi": ("router", "Historical multi-tier router", True),
    "router_e": (
        "evidence router",
        "Evidence-gated router: deterministic -> single LLM -> V4e",
        True,
    ),
    "router_e5": ("evidence router", "Evidence-gated router escalating to V5e (A2A)", True),
}
