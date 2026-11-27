"""Centralized, typed application configuration."""

from opspilot_ai.config.settings import (
    LLMProvider,
    LLMSettings,
    Settings,
    get_settings,
)

__all__ = ["LLMProvider", "LLMSettings", "Settings", "get_settings"]
