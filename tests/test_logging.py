"""Smoke tests for logging configuration."""

from __future__ import annotations

from opspilot_ai.logging import configure_logging, get_logger


def test_configure_and_log_console() -> None:
    configure_logging(level="DEBUG", json=False)
    logger = get_logger("test")
    # Must not raise; secrets are never passed here.
    logger.info("hello", key="value")


def test_configure_json_renderer() -> None:
    configure_logging(level="INFO", json=True)
    logger = get_logger()
    logger.warning("json-event", count=1)


def test_unknown_level_falls_back_to_info() -> None:
    # Invalid level name must not crash configuration.
    configure_logging(level="NOT_A_LEVEL")
    get_logger().info("ok")
