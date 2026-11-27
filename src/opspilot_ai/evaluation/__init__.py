"""Benchmark harness: run architectures against labeled scenarios, score them."""

from opspilot_ai.evaluation.runner import ScenarioOutcome, score_diagnosis
from opspilot_ai.evaluation.scenarios import Scenario, load_scenario, load_scenarios

__all__ = ["Scenario", "ScenarioOutcome", "load_scenario", "load_scenarios", "score_diagnosis"]
