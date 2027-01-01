"""Held-out freeze manifest (Phase 15, final evaluation).

Before the frozen held-out split is opened, everything that can change an
answer or its score is hashed: architecture code and prompts, routing rules,
the evidence gate and its thresholds, the planner, the evaluator, both dataset
snapshots, and the model configuration. ``live_batch --split heldout`` refuses
to run unless the current tree matches this manifest, so held-out results come
from exactly the configuration fixed on dev.

    uv run python -m opspilot_ai.evaluation.freeze --write   # freeze (once, after dev)
    uv run python -m opspilot_ai.evaluation.freeze           # verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src" / "opspilot_ai"
MANIFEST = ROOT / "benchmarks" / "live" / "heldout_freeze.json"

# Directories / files whose content decides a diagnosis or its score.
FROZEN_GLOBS = (
    "architectures/*.py",
    "routing/*.py",
    "guardrails/*.py",
    "a2a/specialists.py",
    "remediation/planner.py",
    "schemas/*.py",
    "tools/topology.py",
    "evaluation/runner.py",
    "evaluation/report.py",
    "evaluation/metrics.py",
    "evaluation/split_catalog.py",
    "evaluation/failure_model.py",
    "evaluation/devops_catalog.py",
    "tools/signatures.py",
)
# Model configuration that changes answers (not keys, URLs or rate limits).
MODEL_FIELDS = ("provider", "model", "model_fast", "model_strong", "temperature", "max_tokens")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def current_state() -> dict[str, Any]:
    from opspilot_ai.config.settings import get_settings
    from opspilot_ai.evaluation.split_catalog import build_split

    files: dict[str, str] = {}
    for pattern in FROZEN_GLOBS:
        for path in sorted(SRC.glob(pattern)):
            files[str(path.relative_to(ROOT))] = _sha(path.read_bytes())
    datasets = {
        split: _sha(("\n".join(c.model_dump_json() for c in build_split(split)) + "\n").encode())
        for split in ("dev", "heldout")
    }
    llm = get_settings().llm
    model = {
        f: (str(getattr(llm, f)) if getattr(llm, f) is not None else None) for f in MODEL_FIELDS
    }
    return {"files": files, "datasets": datasets, "model": model}


def verify_freeze(manifest: Path = MANIFEST) -> list[str]:
    """Differences between the manifest and the current tree; [] means frozen."""
    if not manifest.exists():
        return [f"no freeze manifest at {manifest} (run --write after dev)"]
    frozen = json.loads(manifest.read_text())
    now = current_state()
    problems: list[str] = []
    for section in ("files", "datasets", "model"):
        old, new = frozen[section], now[section]
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                problems.append(f"{section}:{k} changed ({old.get(k)!s:.12} -> {new.get(k)!s:.12})")
    return problems


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--write", action="store_true", help="write the manifest (freeze)")
    a = p.parse_args()
    if a.write:
        from datetime import UTC, datetime

        state = current_state() | {"frozen_at": datetime.now(UTC).isoformat()}
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
        print(f"frozen {len(state['files'])} files, 2 datasets, model {state['model']['model']}")
        return 0
    problems = verify_freeze()
    print("FROZEN: matches manifest" if not problems else "\n".join(problems))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
