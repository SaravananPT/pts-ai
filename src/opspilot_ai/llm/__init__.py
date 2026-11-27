"""Provider-independent LLM client layer.

The rest of OpsPilot AI depends only on the :class:`LLMClient` abstraction and
the :mod:`opspilot_ai.schemas.llm` contracts. Concrete providers are selected
at runtime from configuration via :func:`build_llm_client`.
"""

from opspilot_ai.llm.base import LLMClient, UsageTotals
from opspilot_ai.llm.factory import build_llm_client
from opspilot_ai.llm.mock import MockLLMClient
from opspilot_ai.llm.provider import resolve_model

__all__ = [
    "LLMClient",
    "MockLLMClient",
    "UsageTotals",
    "build_llm_client",
    "resolve_model",
]
