"""The CI secret scan must actually detect credential-shaped strings."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "secret_scan", Path(__file__).resolve().parents[1] / "scripts" / "secret_scan.py"
)
assert _spec and _spec.loader
scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan)


def _hit(text: str) -> set[str]:
    return {name for name, pat in scan.PATTERNS.items() if pat.search(text)}


def test_detects_provider_key_shapes() -> None:
    # Assembled at runtime so this file never contains a matching literal.
    assert "google_api_key" in _hit("key=" + "AI" + "za" + "A1b2C3d4" * 4 + "xyz")
    assert "aws_access_key" in _hit("AK" + "IA" + "ABCDEFGHIJKLMNOP")
    assert "private_key" in _hit("-----BEGIN " + "RSA PRIVATE KEY-----")


def test_ignores_obvious_test_values() -> None:
    assert _hit("api_key=op-key approver-key demo-op-123 SecretStr('x' * 40)") == set()
