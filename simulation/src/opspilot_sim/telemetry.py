"""Telemetry: structured JSON logs, Prometheus metrics, and trace propagation.

This is the signal the OpsPilot agents will later investigate. Keep it honest
and machine-readable: logs are JSON on stdout (captured by ``docker logs``),
metrics are Prometheus text at ``/metrics``, and a trace-id ties a single
request together across the whole service chain.
"""

from __future__ import annotations

import logging
import sys
import uuid
from collections import deque
from contextvars import ContextVar

import structlog
from prometheus_client import Counter, Gauge, Histogram
from structlog.typing import EventDict, WrappedLogger

TRACE_HEADER = "x-trace-id"

# In-memory ring buffer of recent log events, so an investigation tool can query
# logs over HTTP (mirroring a log backend like Loki) without shelling to Docker.
RECENT_LOGS: deque[dict[str, object]] = deque(maxlen=500)
_trace_id: ContextVar[str] = ContextVar("trace_id", default="-")

# --- Prometheus metrics ----------------------------------------------------
REQUESTS = Counter(
    "sim_http_requests_total",
    "Total HTTP requests handled.",
    ["service", "method", "path", "status"],
)
REQUEST_LATENCY = Histogram(
    "sim_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["service", "path"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
DEP_REQUESTS = Counter(
    "sim_dependency_requests_total",
    "Calls made to downstream dependencies.",
    ["service", "dependency", "outcome"],
)
ACTIVE_FAULTS = Gauge(
    "sim_active_faults",
    "Number of active injected faults, by type.",
    ["service", "fault_type"],
)


def configure_logging(service_name: str) -> None:
    """Configure structlog to emit JSON lines on stdout, tagged with service."""
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _add_trace_id,
            _capture_to_ring,
            structlog.processors.EventRenamer("event"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(service=service_name)


def _add_trace_id(_logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
    event_dict.setdefault("trace_id", _trace_id.get())
    return event_dict


def _capture_to_ring(_logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
    RECENT_LOGS.append(dict(event_dict))
    return event_dict


def get_logger() -> structlog.stdlib.BoundLogger:
    return structlog.get_logger()  # type: ignore[no-any-return]


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def set_trace_id(trace_id: str) -> None:
    _trace_id.set(trace_id)


def get_trace_id() -> str:
    return _trace_id.get()
