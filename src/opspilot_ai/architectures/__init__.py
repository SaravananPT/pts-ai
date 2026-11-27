"""The four benchmarked execution architectures (V1..V4) and shared base."""

from opspilot_ai.architectures.base import Architecture, TelemetrySource
from opspilot_ai.architectures.v1_deterministic import V1Deterministic
from opspilot_ai.architectures.v2_single_agent import V2SingleAgent
from opspilot_ai.architectures.v3_sequential import V3Sequential
from opspilot_ai.architectures.v4_langgraph import V4LangGraph

__all__ = [
    "Architecture",
    "TelemetrySource",
    "V1Deterministic",
    "V2SingleAgent",
    "V3Sequential",
    "V4LangGraph",
]
