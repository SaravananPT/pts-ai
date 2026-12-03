"""Typed A2A failures so the orchestrator can never mistake a communication
failure for a successful (empty) diagnosis."""

from __future__ import annotations


class A2AError(Exception):
    """Base class for A2A client-side failures."""


class A2AUnavailableError(A2AError):
    """A specialist could not be reached / did not complete (after retries)."""


class A2ATimeoutError(A2AError):
    """A specialist exceeded the configured request timeout."""


class A2AProtocolError(A2AError):
    """The remote returned a malformed or unparseable A2A response/artifact."""
