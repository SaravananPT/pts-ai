"""Build an architecture by name. Single source used by the CLI and the API.

LLM/LangGraph architectures are imported lazily so a V1-only path needs neither
LangChain nor model configuration.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.config.settings import LLMSettings
from opspilot_ai.tools.telemetry import TelemetryTool
from opspilot_ai.tools.topology import Topology, default_topology

ARCHITECTURE_IDS = (
    "v1",
    "v1_log_rules",
    "llm_single",
    "v2",
    "v3",
    "v4",
    "v4e",
    "v5",
    "v5e",
    "router",
    "router4",
    "router_multi",
    "router_e",
    "router_e5",
)


def build_architecture(
    name: str,
    *,
    telemetry: TelemetrySource | None = None,
    topology: Topology | None = None,
    llm_settings: LLMSettings | None = None,
    shared_invoker: Any | None = None,
) -> Architecture:
    topology = topology or default_topology()
    telemetry = telemetry or TelemetryTool(topology.endpoints())

    def _settings() -> Any:
        from opspilot_ai.config.settings import get_settings

        return llm_settings or get_settings().llm

    def chat_model(model_name: str | None = None) -> Any:
        from opspilot_ai.architectures.langchain_model import build_chat_model

        return build_chat_model(_settings(), model_name=model_name)

    def invoker() -> Any:
        # Shared invocation policy (rate limit, timeout, transient-only retry).
        # P11-11: when a shared_invoker is injected (benchmark runs), reuse the SAME
        # instance across every architecture and cell so the rate limiter is
        # process-wide — not recreated per architecture/case.
        if shared_invoker is not None:
            return shared_invoker
        from opspilot_ai.architectures.langchain_model import LLMInvoker

        return LLMInvoker.from_settings(_settings())

    if name == "v1":
        return V1Deterministic(telemetry, topology)
    if name == "v1_log_rules":
        from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules

        return V1PlusLogRules(telemetry, topology)
    if name == "llm_single":
        from opspilot_ai.architectures.llm_single_call import LLMSingleCall

        return LLMSingleCall(chat_model(), telemetry, topology, invoker=invoker())
    if name == "v2":
        from opspilot_ai.architectures.v2_single_agent import V2SingleAgent

        return V2SingleAgent(chat_model(), telemetry, topology, invoker=invoker())
    if name == "v3":
        from opspilot_ai.architectures.v3_sequential import V3Sequential

        return V3Sequential(chat_model(), telemetry, topology, invoker=invoker())

    def build_v4(profile: str = "historical") -> Architecture:
        from langgraph.checkpoint.memory import InMemorySaver

        from opspilot_ai.architectures.v4_langgraph import V4LangGraph

        ls = _settings()
        # InMemorySaver for the stateless benchmark/API path; a durable SQLite
        # saver is used for the long-running resume flow (see checkpointing.py).
        return V4LangGraph(
            chat_model(),
            telemetry,
            topology,
            fast_model=chat_model(ls.fast_model),
            strong_model=chat_model(ls.strong_model),
            checkpointer=InMemorySaver(),
            invoker=invoker(),
            profile=profile,
        )

    if name == "v4":
        return build_v4()
    if name == "v4e":
        # Phase 15 evidence-gated variant; v4 stays byte-identical (historical).
        return build_v4("evidence")
    if name in ("v5", "v5e"):
        from langgraph.checkpoint.memory import InMemorySaver

        from opspilot_ai.a2a.client import A2ASpecialistClient
        from opspilot_ai.architectures.v5_a2a import V5A2ADistributed
        from opspilot_ai.config.settings import get_settings as _gs

        ls = _settings()
        a2a = _gs().a2a
        key = a2a.api_key.get_secret_value() if a2a.api_key is not None else None

        from opspilot_ai.a2a.auth import audience_for

        jwt = a2a.jwt_secret.get_secret_value() if a2a.jwt_secret is not None else None
        skills = {"telemetry": "analyze_telemetry", "dependency": "analyze_dependencies"}

        def _client(url: str, role: str) -> A2ASpecialistClient:
            return A2ASpecialistClient(
                url,
                api_key=key,
                expected_identity=audience_for(role),
                skill=skills[role],
                jwt_secret=jwt,
                jwt_issuer=a2a.jwt_issuer,
                jwt_ttl_seconds=a2a.jwt_ttl_seconds,
                connect_timeout=a2a.connect_timeout_seconds,
                request_timeout=a2a.request_timeout_seconds,
                max_retries=a2a.max_retries,
                retry_base_delay=a2a.retry_base_delay,
            )

        return V5A2ADistributed(
            chat_model(),
            telemetry,
            topology,
            telemetry_client=_client(a2a.telemetry_url, "telemetry"),
            dependency_client=_client(a2a.dependency_url, "dependency"),
            strong_model=chat_model(ls.strong_model),
            checkpointer=InMemorySaver(),
            invoker=invoker(),
            profile="evidence" if name == "v5e" else "historical",
        )
    if name in ("router", "router4"):
        from opspilot_ai.routing.router import AdaptiveRouter

        v1 = V1Deterministic(telemetry, topology)
        escalation = _build_escalation(name, chat_model, invoker, telemetry, topology)
        adaptive = AdaptiveRouter(v1, escalation)
        if name == "router4":
            # Distinct stored label: router and router4 can share one results store.
            adaptive.name = "adaptive_router_v4"
        return adaptive
    if name == "router_multi":
        from opspilot_ai.architectures.v3_sequential import V3Sequential
        from opspilot_ai.routing.router import MultiTierRouter

        # cheap=V1 (free), mid=V3 (cheapest LLM pipeline), heavy=V4 (parallel+critic).
        return MultiTierRouter(
            V1Deterministic(telemetry, topology),
            V3Sequential(chat_model(), telemetry, topology, invoker=invoker()),
            build_v4(),
        )
    if name in ("router_e", "router_e5"):
        # Phase 15 evidence-based router. Probe = V1+ (log rules), mid = one LLM
        # call, heavy = v4e (router_e) or the distributed v5e (router_e5).
        from opspilot_ai.architectures.llm_single_call import LLMSingleCall
        from opspilot_ai.architectures.v1b_log_rules import V1PlusLogRules
        from opspilot_ai.routing.evidence_router import EvidenceRouter

        heavy = (
            build_architecture(
                "v5e",
                telemetry=telemetry,
                topology=topology,
                llm_settings=llm_settings,
                shared_invoker=shared_invoker,
            )
            if name == "router_e5"
            else build_v4("evidence")
        )
        router = EvidenceRouter(
            telemetry,
            topology,
            V1PlusLogRules(telemetry, topology),
            heavy,
            mid=LLMSingleCall(chat_model(), telemetry, topology, invoker=invoker()),
        )
        if name == "router_e5":
            # Distinct stored label: router_e and router_e5 share run directories,
            # and the resume check keys on the stored name.
            router.name = "evidence_router_a2a"
        return router
    raise ValueError(f"unknown architecture: {name!r} (valid: {', '.join(ARCHITECTURE_IDS)})")


def _build_escalation(
    name: str,
    chat_model: Callable[[str | None], Any],
    invoker: Callable[[], Any],
    telemetry: TelemetrySource,
    topology: Topology,
) -> Architecture:
    if name == "router4":
        from opspilot_ai.architectures.v4_langgraph import V4LangGraph

        return V4LangGraph(chat_model(None), telemetry, topology, invoker=invoker())
    from opspilot_ai.architectures.v2_single_agent import V2SingleAgent

    return V2SingleAgent(chat_model(None), telemetry, topology, invoker=invoker())
