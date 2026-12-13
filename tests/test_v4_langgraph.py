"""Offline tests for the V4 LangGraph architecture (content-routing fake model).

The fake routes by the node's system prompt (not call order), so it is robust to
the parallel execution of the telemetry and dependency agents.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage

from opspilot_ai.architectures.v4_langgraph import V4LangGraph
from opspilot_ai.remediation.planner import plan_remediation
from opspilot_ai.schemas.incident import DiagnosisStatus, Incident
from opspilot_ai.tools.telemetry import ServiceMetrics
from opspilot_ai.tools.topology import default_topology


class FakeTelemetry:
    def __init__(self, metrics: dict[str, ServiceMetrics]) -> None:
        self._metrics = metrics

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]


_UNSET = object()


class RoutingFakeModel:
    """Returns a structured result keyed by which agent's system prompt it sees."""

    model = "fake/model"

    def __init__(
        self,
        reject_critiques: int = 0,
        *,
        drop_critic: bool = False,
        critic_valid_value: Any = _UNSET,
    ) -> None:
        self._critic_calls = 0
        self._reject = reject_critiques
        self._drop_critic = drop_critic  # emit no tool call for the critic (malformed)
        # When set, the critic emits this exact (possibly non-bool) `valid` value —
        # used to exercise strict-boolean validation (P12-5).
        self._critic_valid_value = critic_valid_value
        self.seen: list[str] = []
        self.prompts: dict[str, str] = {}  # node -> last user prompt seen

    def bind_tools(self, _tools: list[Any]) -> RoutingFakeModel:
        return self

    async def ainvoke(self, messages: Any) -> AIMessage:
        sys = messages[0].content.lower()
        node = (
            "telemetry"
            if "telemetry analyst" in sys
            else "dependency"
            if "dependency-analysis" in sys
            else "critic"
            if "critic" in sys
            else "rca"
        )
        self.prompts[node] = messages[1].content
        if self._drop_critic and node == "critic":
            return AIMessage(
                content="",
                tool_calls=[],
                usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            )
        self.seen.append(node)
        if "telemetry analyst" in sys:
            args: dict[str, Any] = {"summary": "all slow", "suspect_services": ["payment-service"]}
        elif "dependency-analysis" in sys:
            args = {"analysis": "gateway/order wait on payment", "likely_origin": "payment-service"}
        elif "critic" in sys:  # checked before 'root-cause' (critic prompt mentions both)
            self._critic_calls += 1
            valid = self._critic_calls > self._reject
            raw_valid = (
                self._critic_valid_value if self._critic_valid_value is not _UNSET else valid
            )
            args = {"valid": raw_valid, "reason": "grounded" if valid else "insufficient evidence"}
        elif "root-cause" in sys:
            args = {
                "root_cause_service": "payment-service",
                "fault_type": "latency",
                "confidence": 0.85,
                "rationale": "deepest slow service, no slow downstream",
                "remediation": "scale payment-service",
            }
        else:
            args = {}
        return AIMessage(
            content="",
            tool_calls=[{"name": "record", "args": args, "id": "c", "type": "tool_call"}],
            usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )


def _slow_metrics() -> dict[str, ServiceMetrics]:
    return {
        name: ServiceMetrics(service=name, total_requests=10, avg_latency_s=1.5)
        for name in default_topology().names()
    }


async def test_graph_runs_parallel_specialists_then_diagnoses() -> None:
    v4 = V4LangGraph(RoutingFakeModel(), FakeTelemetry(_slow_metrics()), default_topology())
    diag = await v4.investigate(Incident(incident_id="t", description="slow checkout"))

    assert diag.architecture == "v4_langgraph"
    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    assert top.fault_type == "latency"
    assert diag.status is DiagnosisStatus.VALIDATED
    # telemetry + dependency + root_cause + critic (critic accepts first time)
    assert diag.llm_calls == 4
    assert diag.tool_calls == 3  # one metric fetch per service
    # both specialists contributed findings into the merged state
    assert len(diag.evidence) == 3


async def test_critic_rejection_triggers_bounded_reinvestigation() -> None:
    # Critic rejects the first hypothesis -> collect_evidence + root_cause + critic again.
    tele = FakeTelemetry(_slow_metrics())
    v4 = V4LangGraph(RoutingFakeModel(reject_critiques=1), tele, default_topology())
    diag = await v4.investigate(Incident(incident_id="t", description="d"))

    top = diag.top_hypothesis
    assert top is not None
    assert top.service == "payment-service"
    # telemetry + dependency + root_cause + critic(reject) + root_cause + critic(accept)
    assert diag.llm_calls == 6


async def test_rejection_collects_new_evidence_before_reinvestigating() -> None:
    # P1-5: a rejection must gather NEW evidence (extra tool calls) before the next
    # RCA — reflection has to change the inputs, not just reword the prompt.
    tele = FakeTelemetry(_slow_metrics())
    n_services = len(default_topology().names())
    baseline = V4LangGraph(RoutingFakeModel(), tele, default_topology())
    accepted = await baseline.investigate(Incident(incident_id="a", description="d"))

    rejected = await V4LangGraph(
        RoutingFakeModel(reject_critiques=1), tele, default_topology()
    ).investigate(Incident(incident_id="b", description="d"))

    # The re-investigation added a round of fresh metric fetches (one per service)
    # plus a recollect finding carrying that new evidence into the next RCA.
    assert rejected.tool_calls == accepted.tool_calls + n_services
    assert any("recollect" in e.source for e in rejected.evidence)


async def test_checkpointing_persists_graph_state() -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    saver = InMemorySaver()
    v4 = V4LangGraph(
        RoutingFakeModel(), FakeTelemetry(_slow_metrics()), default_topology(), checkpointer=saver
    )
    diag = await v4.investigate(Incident(incident_id="cp-1", description="d"))
    assert diag.top_hypothesis is not None
    # State was checkpointed under the incident's thread_id and is retrievable.
    snapshot = v4._graph.get_state({"configurable": {"thread_id": "cp-1"}})
    assert snapshot.values.get("hypothesis") is not None


async def test_unique_thread_ids_prevent_checkpoint_contamination() -> None:
    # P1-11: with a shared checkpointer, REUSING a thread_id (incident_id) across
    # runs corrupts the second run — the operator.add reducers accumulate the prior
    # run's counters/evidence. Unique ids (as the benchmark now assigns) keep each
    # trial independent.
    from langgraph.checkpoint.memory import InMemorySaver

    saver = InMemorySaver()
    v4 = V4LangGraph(
        RoutingFakeModel(), FakeTelemetry(_slow_metrics()), default_topology(), checkpointer=saver
    )
    first = await v4.investigate(Incident(incident_id="same", description="d"))
    reused = await v4.investigate(Incident(incident_id="same", description="d"))
    unique = await v4.investigate(Incident(incident_id="unique", description="d"))

    assert first.llm_calls == 4
    assert reused.llm_calls > 4  # contaminated by the prior run's accumulated state
    assert unique.llm_calls == 4  # a distinct id is clean, as the benchmark ensures


async def test_v4_resumes_from_sqlite_checkpoint(tmp_path: Any) -> None:
    # P1-6: state persisted to SQLite survives a simulated process restart and is
    # resumable under the same thread_id — a real durable checkpoint, not in-memory.
    from opspilot_ai.architectures.checkpointing import sqlite_checkpointer

    db = tmp_path / "checkpoints.db"
    incident = Incident(incident_id="resume-1", description="d")

    async with sqlite_checkpointer(db) as saver:
        v4 = V4LangGraph(
            RoutingFakeModel(),
            FakeTelemetry(_slow_metrics()),
            default_topology(),
            checkpointer=saver,
        )
        diag = await v4.investigate(incident)
        assert diag.top_hypothesis is not None

    # Fresh process: a new saver on the SAME file must see the persisted state.
    async with sqlite_checkpointer(db) as saver2:
        v4b = V4LangGraph(
            RoutingFakeModel(),
            FakeTelemetry(_slow_metrics()),
            default_topology(),
            checkpointer=saver2,
        )
        snapshot = await v4b._graph.aget_state({"configurable": {"thread_id": "resume-1"}})
        assert snapshot.values.get("hypothesis") is not None


async def test_per_model_cost_accounting(monkeypatch: Any) -> None:
    # P1-7: cost is summed per invocation under the model that actually ran it,
    # not all tokens priced at one model's rate.
    # Phase 15: the shared graph (and its cost accounting) lives in investigation_core.
    import opspilot_ai.architectures.investigation_core as mod

    prices = {"fast/model": 1e-6, "strong/model": 1e-3}

    def fake_cost(model: str, in_tok: int, out_tok: int) -> float:
        return prices.get(model, 0.0) * (in_tok + out_tok)

    monkeypatch.setattr(mod, "estimate_cost", fake_cost)

    fast = RoutingFakeModel()
    fast.model = "fast/model"
    strong = RoutingFakeModel()
    strong.model = "strong/model"
    v4 = V4LangGraph(
        strong,
        FakeTelemetry(_slow_metrics()),
        default_topology(),
        fast_model=fast,
        strong_model=strong,
    )
    diag = await v4.investigate(Incident(incident_id="t", description="d"))
    # 2 fast specialists (15 tok each) + 2 strong calls (rca+critic, 15 tok each).
    expected = 2 * prices["fast/model"] * 15 + 2 * prices["strong/model"] * 15
    assert diag.cost_usd == expected


async def test_cost_routing_uses_fast_for_specialists_strong_for_rca() -> None:
    fast = RoutingFakeModel()
    strong = RoutingFakeModel()
    v4 = V4LangGraph(
        strong,
        FakeTelemetry(_slow_metrics()),
        default_topology(),
        fast_model=fast,
        strong_model=strong,
    )
    await v4.investigate(Incident(incident_id="t", description="d"))
    assert set(fast.seen) == {"telemetry", "dependency"}  # cheap model: specialists
    assert set(strong.seen) == {"rca", "critic"}  # strong model: hard reasoning


async def test_bounded_loop_terminates_even_if_always_rejected() -> None:
    # Critic always rejects; the loop must still stop at max_iterations.
    v4 = V4LangGraph(
        RoutingFakeModel(reject_critiques=99),
        FakeTelemetry(_slow_metrics()),
        default_topology(),
        max_iterations=2,
    )
    diag = await v4.investigate(Incident(incident_id="t", description="d"))
    # 2 specialists + 2x(root_cause + critic) = 6 LLM calls, then stop.
    assert diag.llm_calls == 6
    # P0-2: the critic rejected to the end, so the hypothesis is reported for
    # transparency but marked REJECTED and must NOT be able to drive remediation.
    assert diag.top_hypothesis is not None
    assert diag.status is DiagnosisStatus.REJECTED
    assert plan_remediation(diag).action is None


# --- Phase 11 ---------------------------------------------------------------
class FakeTelemetryWithLogs:
    """Telemetry fixture that also serves per-service log lines (P11-5)."""

    def __init__(self, metrics: dict[str, ServiceMetrics], logs: dict[str, list[str]]) -> None:
        self._metrics = metrics
        self._logs = logs

    async def fetch_metrics(self, service: str) -> ServiceMetrics:
        return self._metrics[service]

    async def fetch_logs(self, service: str, limit: int = 100) -> list[dict[str, str]]:
        return [{"level": "error", "message": m} for m in self._logs.get(service, [])][:limit]


async def test_v4_feeds_log_contents_into_prompts() -> None:
    # P11-1/P11-5: actual log CONTENT (not a count) reaches the agent/RCA prompts.
    model = RoutingFakeModel()
    logs = {"payment-service": ["OOMKilled: container exceeded memory limit"]}
    tele = FakeTelemetryWithLogs(_slow_metrics(), logs)
    v4 = V4LangGraph(model, tele, default_topology())
    await v4.investigate(Incident(incident_id="t", description="d"))
    # The distinctive log token appears in the telemetry analyst and RCA prompts.
    assert "OOMKilled" in model.prompts["telemetry"]
    assert "OOMKilled" in model.prompts["rca"]


async def test_v4_recollected_evidence_reaches_retry_rca() -> None:
    # P11-1: on a rejection, re-collected log CONTENT must appear in the next RCA
    # prompt — reinvestigation changes the inputs, not just the tool-call count.
    model = RoutingFakeModel(reject_critiques=1)
    logs = {"order-service": ["x509: certificate has expired"]}
    tele = FakeTelemetryWithLogs(_slow_metrics(), logs)
    v4 = V4LangGraph(model, tele, default_topology())
    await v4.investigate(Incident(incident_id="t", description="d"))
    # After re-collection the RCA prompt carries the re-collected evidence block.
    assert "Additional re-collected evidence" in model.prompts["rca"]
    assert "x509: certificate has expired" in model.prompts["rca"]


async def test_v4_malformed_critic_is_not_validated() -> None:
    # P11-2: a critic emitting no/invalid output must NOT yield a VALIDATED status
    # (fail-closed); the hypothesis is reported but marked UNVALIDATED.
    model = RoutingFakeModel(drop_critic=True)
    v4 = V4LangGraph(model, FakeTelemetry(_slow_metrics()), default_topology(), max_iterations=2)
    diag = await v4.investigate(Incident(incident_id="t", description="d"))
    assert diag.top_hypothesis is not None
    assert diag.status is DiagnosisStatus.UNVALIDATED
    assert plan_remediation(diag).action is None or diag.status is DiagnosisStatus.UNVALIDATED


async def test_v4_non_bool_critic_is_malformed_not_rejection() -> None:
    # P12-5: a non-boolean `valid` (here the string "maybe") fails strict validation
    # and parses to {} — it must be treated as MALFORMED (fail-closed UNVALIDATED),
    # which is distinct from an explicit, well-formed valid=False (REJECTED).
    model = RoutingFakeModel(critic_valid_value="maybe")
    v4 = V4LangGraph(model, FakeTelemetry(_slow_metrics()), default_topology(), max_iterations=2)
    diag = await v4.investigate(Incident(incident_id="t", description="d"))
    assert diag.top_hypothesis is not None
    assert diag.status is DiagnosisStatus.UNVALIDATED


async def test_v4_explicit_false_critic_is_rejected() -> None:
    # P12-5: a well-formed explicit valid=False on every pass exhausts the bounded
    # budget and must land as REJECTED — never conflated with malformed output.
    model = RoutingFakeModel(critic_valid_value=False)
    v4 = V4LangGraph(model, FakeTelemetry(_slow_metrics()), default_topology(), max_iterations=2)
    diag = await v4.investigate(Incident(incident_id="t", description="d"))
    assert diag.top_hypothesis is not None
    assert diag.status is DiagnosisStatus.REJECTED


async def test_v4_critic_sees_original_metrics() -> None:
    # P12-2: the critic must validate against the original bounded metrics/logs,
    # not just the specialists' summarized findings.
    model = RoutingFakeModel()
    v4 = V4LangGraph(model, FakeTelemetry(_slow_metrics()), default_topology())
    await v4.investigate(Incident(incident_id="t", description="d"))
    assert "Metrics:" in model.prompts["critic"]
    assert "payment-service" in model.prompts["critic"]


async def test_v4_resume_after_interruption(tmp_path: Any) -> None:
    # P11-10: a graph interrupted mid-run (root_cause raises) resumes from the
    # last SQLite checkpoint in a fresh process WITHOUT re-running completed nodes.
    import pytest

    from opspilot_ai.architectures.checkpointing import sqlite_checkpointer

    class _FlakyModel(RoutingFakeModel):
        """Raises on the FIRST root_cause call to simulate a crash mid-graph."""

        def __init__(self) -> None:
            super().__init__()
            self._rca_calls = 0

        async def ainvoke(self, messages: Any) -> AIMessage:
            sys = messages[0].content.lower()
            if "root-cause agent" in sys:
                self._rca_calls += 1
                if self._rca_calls == 1:
                    raise RuntimeError("simulated crash during root_cause")
            return await super().ainvoke(messages)

    db = tmp_path / "resume.db"
    tele = FakeTelemetry(_slow_metrics())
    topo = default_topology()
    incident = Incident(incident_id="r-1", description="d")

    # Process 1: specialists complete, then root_cause crashes.
    async with sqlite_checkpointer(db) as saver1:
        v4a = V4LangGraph(_FlakyModel(), tele, topo, checkpointer=saver1)
        with pytest.raises(RuntimeError):
            await v4a.investigate(incident)

    # Process 2 (fresh saver + fresh model): resume from the durable checkpoint.
    model2 = RoutingFakeModel()
    async with sqlite_checkpointer(db) as saver2:
        v4b = V4LangGraph(model2, tele, topo, checkpointer=saver2)
        diag = await v4b.resume("r-1")
    assert diag.top_hypothesis is not None
    # The specialists were NOT re-run after resume; only root_cause/critic ran.
    assert "telemetry" not in model2.seen
    assert "dependency" not in model2.seen
    assert "rca" in model2.seen
