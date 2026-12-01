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
# Held-out, harder incidents authored in Phase 10 (kept out of the core suite so
# the core benchmark is unchanged). See docs/PHASE_10_EVALUATION.md.
HELD_OUT_SCENARIOS_DIR = DEFAULT_SCENARIOS_DIR / "held_out"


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
    # Taxonomy label for per-class benchmark reporting (Phase 10), e.g.
    # "cascade", "soft-degradation", "competing-hypothesis".
    incident_class: str = "uncategorized"
    title: str = ""
    description: str = ""
    # Optional customer-facing symptom shown to the architecture at trigger time.
    # If unset, one is derived from the entry point (never naming the root cause).
    symptom: str = ""
    inject: list[FaultInjection] = Field(default_factory=list)
    drive: DriveSpec
    expected_root_cause: RootCause
    # Additional concurrent root causes for multi-fault scenarios (P1-12). The
    # primary cause above is the blocking one; these are secondary/latent.
    expected_root_causes_secondary: list[RootCause] = Field(default_factory=list)
    # A healthy scenario (no fault injected): the correct behaviour is to abstain
    # and NOT remediate (Phase-13). Any hypothesis is a false positive.
    expected_healthy: bool = False
    # Failure mechanism (cause), distinct from the observable symptom/fault_type.
    mechanism: str = ""

    def all_expected_root_causes(self) -> list[RootCause]:
        """Primary (blocking) cause first, then any secondary causes."""
        return [self.expected_root_cause, *self.expected_root_causes_secondary]

    def symptom_description(self) -> str:
        """A leak-free description for the architecture (P1-9).

        Describes only the customer-facing symptom at the entry point — never the
        root-cause service or fault type, which the scenario id/title/explanation
        would otherwise reveal. An on-call engineer starts from exactly this.
        """
        if self.symptom:
            return self.symptom
        return (
            f"Customer-facing requests to {self.drive.target}{self.drive.path} are "
            f"failing or degraded. Investigate and determine the root cause."
        )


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
