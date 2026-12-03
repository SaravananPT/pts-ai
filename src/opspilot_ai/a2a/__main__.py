"""Run one A2A specialist server: ``python -m opspilot_ai.a2a``.

Role, host and port come from ``OPSPILOT_A2A__{ROLE,HOST,PORT}`` (one image,
role via env — mirrors the simulation). JSONRPC-over-HTTP; card at
``/.well-known/agent-card.json``.
"""

from __future__ import annotations

import uvicorn

from opspilot_ai.a2a.agent_server import build_app
from opspilot_ai.config.settings import get_settings
from opspilot_ai.logging import configure_logging


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    app = build_app(settings.a2a.role)
    uvicorn.run(app, host=settings.a2a.host, port=settings.a2a.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
