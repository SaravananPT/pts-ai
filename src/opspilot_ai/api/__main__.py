"""Run the API: ``python -m opspilot_ai.api`` (or ``make api``)."""

from __future__ import annotations

import uvicorn


def main() -> None:
    uvicorn.run("opspilot_ai.api.app:create_app", factory=True, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
