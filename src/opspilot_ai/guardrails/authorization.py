"""Deterministic authorization for remediation actions.

CRITICAL SAFETY PROPERTY: whether an action is permitted is decided here, in
plain Python, by an explicit allow-list — **never by the LLM**. The LLM may
*propose*; it can never *authorize*. This is the enforcement point that stops
hallucinated or injected actions from reaching the executor.
"""

from __future__ import annotations

from collections.abc import Iterable

from opspilot_ai.schemas.remediation import AuthorizationResult, RemediationAction


class ActionAuthorizer:
    """Allow an action only if its (type, target) is on the explicit allow-list."""

    def __init__(
        self,
        allowed_actions: Iterable[str],
        allowed_targets: Iterable[str],
    ) -> None:
        self._allowed_actions = frozenset(allowed_actions)
        self._allowed_targets = frozenset(allowed_targets)

    def authorize(self, action: RemediationAction) -> AuthorizationResult:
        if action.action_type not in self._allowed_actions:
            return AuthorizationResult(
                allowed=False,
                reason=f"action_type '{action.action_type}' not in allow-list",
            )
        if action.target not in self._allowed_targets:
            return AuthorizationResult(
                allowed=False,
                reason=f"target '{action.target}' is not an authorized service",
            )
        if action.risk == "high" and not action.reversible:
            return AuthorizationResult(
                allowed=False,
                reason="irreversible high-risk actions require manual change control",
            )
        return AuthorizationResult(allowed=True, reason="within policy")
