"""Operational runbooks + keyword retrieval (the Knowledge agent capability).

Retrieval is keyword-scored (fault type + symptom terms) — no embeddings, no
vector DB. The interface is the seam to upgrade to semantic (pgvector) retrieval
later; for a handful of runbooks, keyword scoring is honest and sufficient.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field


class Runbook(BaseModel):
    """A remediation playbook for a class of incident."""

    id: str
    title: str
    fault_types: list[str] = Field(description="Fault types this runbook addresses.")
    keywords: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)

    def score(self, fault_type: str, terms: list[str]) -> int:
        """Relevance score: a strong match on fault type, plus keyword overlap."""
        score = 5 if fault_type in self.fault_types else 0
        hay = " ".join(self.keywords).lower()
        score += sum(1 for t in terms if t and t.lower() in hay)
        return score


class RunbookLibrary:
    def __init__(self, runbooks: list[Runbook]) -> None:
        self._runbooks = runbooks

    def all(self) -> list[Runbook]:
        return list(self._runbooks)

    def retrieve(self, fault_type: str, query: str = "") -> Runbook | None:
        """Return the single most relevant runbook, or None if nothing matches."""
        terms = re.findall(r"[a-zA-Z0-9_-]+", query.lower())
        ranked = sorted(self._runbooks, key=lambda r: r.score(fault_type, terms), reverse=True)
        if not ranked:
            return None
        best = ranked[0]
        return best if best.score(fault_type, terms) > 0 else None


def default_runbooks() -> RunbookLibrary:
    return RunbookLibrary(
        [
            Runbook(
                id="rb-latency",
                title="Service latency / slow dependency",
                fault_types=["latency"],
                keywords=["latency", "slow", "timeout", "p99", "saturation", "degradation"],
                steps=[
                    "Confirm the slow service is the deepest one with no slow downstream.",
                    "Check resource saturation (CPU, connections) and recent deploys.",
                    "Scale out or restart the service; investigate the external dependency.",
                ],
            ),
            Runbook(
                id="rb-error",
                title="Elevated 5xx error rate",
                fault_types=["error"],
                keywords=["error", "5xx", "exception", "500", "503", "bad deploy"],
                steps=[
                    "Identify the service erroring at the origin (not just surfacing 5xx).",
                    "Check the most recent deploy/config change; roll back if implicated.",
                    "Restart the service and watch the error rate.",
                ],
            ),
            Runbook(
                id="rb-crash",
                title="Service crash / unavailable",
                fault_types=["crash"],
                keywords=[
                    "crash",
                    "oom",
                    "exit",
                    "unreachable",
                    "connection refused",
                    "restart loop",
                ],
                steps=[
                    "Confirm the process exited (connection errors from callers).",
                    "Check crash logs and resource limits (OOM).",
                    "Restart the service; if it crash-loops, roll back and page the owner.",
                ],
            ),
            # Phase 15: the planner supports `cpu` faults, but no runbook covered
            # them (found by evaluation/retrieval_eval.py: 5 cases got nothing).
            Runbook(
                id="rb-cpu",
                title="CPU saturation / throttling",
                fault_types=["cpu"],
                keywords=["cpu", "throttled", "throttling", "saturation", "hot loop", "load"],
                steps=[
                    "Confirm CPU saturation or cgroup throttling on the service itself.",
                    "Check for a recent deploy, hot loop, or traffic spike driving the load.",
                    "Restart or scale out the service; raise the CPU limit if it is undersized.",
                ],
            ),
            Runbook(
                id="rb-memory",
                title="Memory growth / leak",
                fault_types=["memory"],
                keywords=["memory", "leak", "oom", "heap", "rss", "growth"],
                steps=[
                    "Confirm steadily rising memory with no plateau.",
                    "Restart to recover immediately; capture a heap profile first if safe.",
                    "File a bug with the leak evidence; schedule a fix.",
                ],
            ),
        ]
    )
