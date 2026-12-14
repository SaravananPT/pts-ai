"""Prometheus metrics for the API (Phase 15). One registry per app instance, so
tests and multiple apps never collide on global registration."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

from opspilot_ai.schemas.incident import Diagnosis


class ApiMetrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.http_requests = Counter(
            "opspilot_http_requests_total",
            "HTTP requests",
            ["method", "route", "status"],
            registry=self.registry,
        )
        self.http_latency = Histogram(
            "opspilot_http_request_seconds",
            "HTTP request latency",
            ["route"],
            registry=self.registry,
        )
        self.diagnoses = Counter(
            "opspilot_diagnoses_total",
            "Diagnoses by architecture and verdict",
            ["architecture", "verdict"],
            registry=self.registry,
        )
        self.llm_calls = Counter(
            "opspilot_llm_calls_total", "LLM calls", ["architecture"], registry=self.registry
        )
        self.tokens = Counter(
            "opspilot_llm_tokens_total", "LLM tokens", ["architecture"], registry=self.registry
        )
        self.cost = Counter(
            "opspilot_llm_cost_usd_total",
            "Estimated LLM cost (list price, USD)",
            ["architecture"],
            registry=self.registry,
        )
        self.diagnosis_latency = Histogram(
            "opspilot_diagnosis_seconds",
            "Diagnosis latency",
            ["architecture"],
            registry=self.registry,
        )
        self.a2a_phase = Histogram(
            "opspilot_a2a_phase_seconds",
            "A2A latency attribution per investigation (V5 only)",
            ["phase"],
            registry=self.registry,
        )
        self.remediation = Counter(
            "opspilot_remediation_transitions_total",
            "Remediation workflow transitions",
            ["state"],
            registry=self.registry,
        )

    def observe_diagnosis(self, d: Diagnosis) -> None:
        arch = d.architecture.split("->")[0]  # bounded label set (no per-tier explosion)
        verdict = d.verdict.value if d.verdict else ("incident" if d.top_hypothesis else "none")
        self.diagnoses.labels(arch, verdict).inc()
        self.llm_calls.labels(arch).inc(d.llm_calls)
        self.tokens.labels(arch).inc(d.tokens)
        self.cost.labels(arch).inc(d.cost_usd)
        self.diagnosis_latency.labels(arch).observe(d.latency_s)
        for phase in ("wall_s", "transport_s", "agent_inference_s", "discovery_s", "retry_s"):
            if phase in d.a2a_timing:
                self.a2a_phase.labels(phase.removesuffix("_s")).observe(d.a2a_timing[phase])

    def render(self) -> bytes:
        return generate_latest(self.registry)
