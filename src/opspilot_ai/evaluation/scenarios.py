"""Load labeled incident scenarios — the benchmark ground truth.

Scenarios live in ``simulation/scenarios/*.yaml`` (see ADR-0003). Each encodes
the fault(s) to inject, how to drive traffic, and the known root cause.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

# Repo-relative default location of scenario files.
DEFAULT_SCENARIOS_DIR = Path(__file__).resolve().parents[3] / "simulation" / "scenarios"


class RootCause(BaseModel):
    service: str
    fault_type: str
    explanation: str = ""


class FaultInjection(BaseModel):
    service: str
    fault: dict[str, object]


class DriveSpec(BaseModel):
    target: str
    path: str
    requests: int = 10


class Scenario(BaseModel):
    id: str
    difficulty: str = "unknown"
    title: str = ""
    description: str = ""
    inject: list[FaultInjection] = Field(default_factory=list)
    drive: DriveSpec
    expected_root_cause: RootCause


def load_scenario(scenario_id: str, scenarios_dir: Path = DEFAULT_SCENARIOS_DIR) -> Scenario:
    path = scenarios_dir / f"{scenario_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"scenario not found: {path}")
    return Scenario.model_validate(yaml.safe_load(path.read_text()))


def load_scenarios(scenarios_dir: Path = DEFAULT_SCENARIOS_DIR) -> list[Scenario]:
    scenarios = [
        Scenario.model_validate(yaml.safe_load(p.read_text()))
        for p in sorted(scenarios_dir.glob("*.yaml"))
    ]
    return scenarios
