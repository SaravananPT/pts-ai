"""Durable, append-only store of benchmark outcomes so a quota-limited live run
can resume without repeating completed cases.

A live comparison over the production suite can exceed Gemini's daily request
quota (500 RPD), so it must run across several invocations/days. Each successful
(architecture, scenario) cell is appended as one JSON line the moment it completes
and flushed to disk. On resume we skip any cell already present. Only SUCCESSFUL
attempts are persisted — provider/infra failures (e.g. a 429 when the daily quota
is hit) are deliberately NOT recorded, so they are retried on the next run rather
than frozen as a permanent error.
"""

from __future__ import annotations

from pathlib import Path

from opspilot_ai.evaluation.runner import ScenarioOutcome


class LiveResultStore:
    """Append-only JSONL store keyed by (architecture, scenario_id)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._outcomes: list[ScenarioOutcome] = []
        self._done: set[tuple[str, str]] = set()
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                o = ScenarioOutcome.model_validate_json(line)
                self._outcomes.append(o)
                self._done.add((o.architecture, o.scenario_id))

    def is_done(self, architecture: str, scenario_id: str) -> bool:
        return (architecture, scenario_id) in self._done

    def append(self, outcome: ScenarioOutcome) -> None:
        """Persist one completed cell immediately (fsync-flushed line)."""
        key = (outcome.architecture, outcome.scenario_id)
        if key in self._done:
            return
        with self.path.open("a") as fh:
            fh.write(outcome.model_dump_json() + "\n")
            fh.flush()
        self._outcomes.append(outcome)
        self._done.add(key)

    def __len__(self) -> int:
        return len(self._outcomes)

    def for_arch(self, architecture: str) -> list[ScenarioOutcome]:
        return [o for o in self._outcomes if o.architecture == architecture]

    def architectures(self) -> list[str]:
        # Preserve first-seen order.
        seen: list[str] = []
        for o in self._outcomes:
            if o.architecture not in seen:
                seen.append(o.architecture)
        return seen
