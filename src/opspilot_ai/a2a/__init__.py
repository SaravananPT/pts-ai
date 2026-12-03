"""V5 distributed multi-agent layer over the official A2A protocol.

Two specialist roles (telemetry, dependency) run as independent A2A servers; the
V5 LangGraph orchestrator (``architectures/v5_a2a.py``) is the A2A client. The
specialist *logic and prompts* are reused verbatim from V4
(``architectures/v4_langgraph.py``) so V4 and V5 differ only in the transport —
in-process shared state (V4) vs standardized remote A2A calls (V5).
"""
