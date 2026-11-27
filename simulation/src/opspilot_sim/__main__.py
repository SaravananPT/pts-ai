"""Entrypoint: ``python -m opspilot_sim`` runs the service described by env."""

from __future__ import annotations

import uvicorn

from opspilot_sim.config import load_config


def main() -> None:
    config = load_config()
    uvicorn.run(
        "opspilot_sim.app:create_app",
        factory=True,
        host="0.0.0.0",  # container service must bind all interfaces
        port=config.port,
        log_config=None,  # we emit our own structured JSON logs
        access_log=False,
    )


if __name__ == "__main__":
    main()
