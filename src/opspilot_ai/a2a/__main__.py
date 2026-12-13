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
    # Bounded graceful shutdown: on SIGTERM uvicorn stops accepting connections and
    # lets in-flight A2A tasks finish for up to 10 s (compose stop_grace_period 15 s).
    uvicorn.run(
        app,
        host=settings.a2a.host,
        port=settings.a2a.port,
        log_level="info",
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
