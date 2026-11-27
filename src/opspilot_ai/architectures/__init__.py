"""The four benchmarked execution architectures (V1..V4) and shared base."""

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.v1_deterministic import V1Deterministic

__all__ = ["Architecture", "TelemetrySource", "V1Deterministic"]
