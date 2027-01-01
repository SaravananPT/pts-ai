"""Run the API: ``python -m opspilot_ai.api`` (or ``make api``)."""

from __future__ import annotations

import uvicorn

from opspilot_ai.config.settings import get_settings


def main() -> None:
    s = get_settings()
    # Bounded graceful shutdown: on SIGTERM, stop accepting connections and let
    # in-flight requests finish for up to 10 s (compose stop_grace_period 15 s).
    uvicorn.run(
        "opspilot_ai.api.app:create_app",
        factory=True,
        host=s.api_host,
        port=s.api_port,
        timeout_graceful_shutdown=10,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
