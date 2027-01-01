"""Execute authorized remediation actions via deterministic, validated tools.

Least privilege: this executor can only `docker compose restart` a container
from a fixed, known set of services — nothing else. It shells out to a single,
fully-specified command with no user-controlled string interpolation beyond a
validated service name. A restart is a safe, reversible first response to an
already-failing service; it is NOT idempotent in the strict sense (it drops
in-flight work and resets process state), so it is chosen for safety only.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from opspilot_ai.schemas.remediation import RemediationAction

_COMPOSE_FILE = Path(__file__).resolve().parents[3] / "simulation" / "docker-compose.yml"

# A runner takes argv and returns (returncode, output); injectable for tests.
Runner = Callable[[list[str]], tuple[int, str]]


class ExecutionError(Exception):
    """An authorized action failed to execute."""


class ExecutionTimeoutError(ExecutionError):
    """No answer in time. The action MAY have happened: check the service."""


_TIMEOUT_S = 90.0


def _subprocess_runner(argv: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise ExecutionTimeoutError(
            f"no answer after {_TIMEOUT_S:.0f}s; the restart may have happened"
        ) from exc
    return proc.returncode, (proc.stdout + proc.stderr).strip()


class DockerRestartExecutor:
    """Restarts a single, allow-listed simulation container."""

    def __init__(self, allowed_services: frozenset[str], *, runner: Runner | None = None) -> None:
        self._allowed = allowed_services
        self._runner = runner or _subprocess_runner

    def execute(self, action: RemediationAction) -> str:
        if action.action_type != "restart_service":
            raise ExecutionError(f"unsupported action_type: {action.action_type}")
        # Defense in depth: re-validate the target even though the authorizer ran.
        if action.target not in self._allowed:
            raise ExecutionError(f"refusing to act on non-allowed target: {action.target}")

        container = f"opspilot-{action.target}"
        argv = ["docker", "compose", "-f", str(_COMPOSE_FILE), "restart", action.target]
        code, output = self._runner(argv)
        if code != 0:
            raise ExecutionError(f"restart of {container} failed (code {code}): {output}")
        return f"restarted {container}"
