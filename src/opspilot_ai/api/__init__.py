"""FastAPI backend exposing OpsPilot AI over HTTP."""

from opspilot_ai.api.app import create_app

__all__ = ["create_app"]
