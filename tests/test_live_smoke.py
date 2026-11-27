"""Live, opt-in smoke test — proves real end-to-end provider connectivity.

BILLABLE / networked. Skipped by default; runs only with ``--run-live`` and a
configured API key (loaded from ``.env`` via settings). Keep it a single, tiny
call to respect free-tier quotas.

    uv run pytest tests/test_live_smoke.py --run-live -s
"""

from __future__ import annotations

import pytest

from opspilot_ai.config.settings import get_settings
from opspilot_ai.llm import build_llm_client
from opspilot_ai.schemas.llm import Message

pytestmark = pytest.mark.live


async def test_provider_live_smoke() -> None:
    get_settings.cache_clear()
    settings = get_settings()
    if settings.llm.api_key is None:
        pytest.skip("No OPSPILOT_LLM__API_KEY configured; set it in .env to run live.")

    client = build_llm_client(settings)
    response = await client.complete(
        [
            Message.system("You are a terse assistant. Answer in one word only."),
            Message.user("Reply with the single word: pong"),
        ]
    )

    print(
        f"\n[LIVE] model={response.model} "
        f"content={response.content.strip()!r} "
        f"finish={response.finish_reason} "
        f"tokens={response.usage.total_tokens} "
        f"(prompt={response.usage.prompt_tokens}, completion={response.usage.completion_tokens}) "
        f"cost=${response.cost_usd:.6f}"
    )

    assert response.content.strip() != ""
    assert response.usage.total_tokens > 0
    assert client.usage_total.calls == 1
