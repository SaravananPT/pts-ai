"""Fail if a tracked file contains something shaped like a real credential.

A cheap, dependency-free CI gate (Phase 15). Patterns cover the providers this
project can use; test fixtures use obviously fake values that do not match.
    uv run python scripts/secret_scan.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "anthropic_key": re.compile(r"sk-ant-[0-9A-Za-z_\-]{20,}"),
    "openai_key": re.compile(r"sk-(?:proj-)?[0-9A-Za-z]{32,}"),
    "groq_key": re.compile(r"gsk_[0-9A-Za-z]{40,}"),
    "aws_access_key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "langfuse_secret": re.compile(r"sk-lf-[0-9a-f\-]{30,}"),
}
SKIP_SUFFIXES = (".png", ".jpg", ".ico", ".lock", ".svg", ".woff", ".woff2")


def main() -> int:
    files = subprocess.run(
        ["git", "ls-files"], capture_output=True, text=True, check=True
    ).stdout.split()
    hits: list[str] = []
    for f in files:
        if f.endswith(SKIP_SUFFIXES) or f.startswith("frontend/node_modules"):
            continue
        try:
            text = Path(f).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, pat in PATTERNS.items():
            if pat.search(text):
                hits.append(f"{f}: {name}")  # never print the match itself
    if hits:
        print("FAIL: possible credentials in tracked files:\n  " + "\n  ".join(hits))
        return 1
    print(f"OK: secret scan clean ({len(files)} tracked files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
