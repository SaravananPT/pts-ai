"""Offline model for the A2A specialist containers (``OPSPILOT_LLM__PROVIDER=mock``).

Used to test container lifecycle, memory and the A2A protocol **without network
or billable calls** (Phase 15, G3). It is deliberately NOT a fake invoker: it is
a real ``ChatLiteLLM`` going through LiteLLM's real completion pipeline (request
building, response objects, usage accounting) with LiteLLM's built-in
``mock_tool_calls`` short-circuiting the HTTP request. That way the memory and
code path measured in a soak test are the production ones minus the network.

The answer is a fixed, schema-valid finding per role. It says nothing about
model quality and must never be reported as an accuracy result.
"""

from __future__ import annotations

import json
from typing import Any

from opspilot_ai.a2a.specialists import ROLE_DEPENDENCY, ROLE_TELEMETRY

_MOCK_ARGS: dict[str, dict[str, Any]] = {
    ROLE_TELEMETRY: {"summary": "mock telemetry finding (offline)", "suspect_services": []},
    ROLE_DEPENDENCY: {"analysis": "mock dependency finding (offline)", "likely_origin": ""},
}


def build_offline_model(role: str) -> Any:
    """A ChatLiteLLM that returns a schema-valid tool call for ``role`` offline."""
    from langchain_litellm import ChatLiteLLM

    call = {
        "id": f"mock-{role}",
        "type": "function",
        "function": {"name": "record", "arguments": json.dumps(_MOCK_ARGS[role])},
    }
    # The model id only labels the request; mock_tool_calls prevents any HTTP call.
    return ChatLiteLLM(
        model="mock/offline-specialist",
        custom_llm_provider="openai",
        model_kwargs={"mock_tool_calls": [call], "mock_response": ""},
    )
