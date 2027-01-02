"""100 more hard cases, with failures written by an independent author.

The router scored 94 on ``hard_cases_v2``, but one author wrote both. Here the 20
failures and all misleading and alarming lines come from another AI system (OpenAI
Codex, gpt-6.3-astra), which was given only ``author_prompt.txt``: it did not see the
router, the rules or any earlier case. Its first answer is stored unedited in
``failures.json``. The way failures spread through the three services is unchanged.

Fixed and committed before the router, the rules or the LLM saw them:

* The router is the one that scored 94 (``bdeec41``), unchanged.
* Main question: router (``router_e``) vs log rules (``v1_log_rules``), number correct by
  the normal scorer on the first attempt, exact McNemar test, two-sided, 5%.
* Second question: router vs one plain LLM call (``llm_single``), same test.
* These 100 are reported on their own first, then together with ``hard_cases_v2`` as 200.
* A failed provider call counts as wrong on the first attempt; a retry is reported apart.
* Published whoever wins. Nothing is tuned on these cases.

Limits: synthetic, three services, and the author is an AI, not a real outage.

    python -m opspilot_ai.evaluation.hard_cases_v3 [--check]
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from opspilot_ai.evaluation import hard_cases
from opspilot_ai.evaluation.devops_catalog import DevOpsCase
from opspilot_ai.evaluation.heldout_v2 import ROOT, run_cli
from opspilot_ai.tools.topology import default_topology

_DIR: Path = ROOT / "evaluation_data" / "hard_cases_v3"
DATA_PATH: Path = _DIR / "cases.jsonl"
REPORT_PATH: Path = ROOT / "benchmarks" / "hard_cases_v3_deterministic.json"


def build_cases() -> list[DevOpsCase]:
    written: dict[str, Any] = json.loads((_DIR / "failures.json").read_text())
    return hard_cases.build_cases(
        written["failures"],
        tuple(written["misleading"]),
        tuple(written["scary_but_fine"]),
        id_prefix="p19-hard",
        seed="hard-cases-v3",
    )


def main() -> int:
    return run_cli("hard_cases_v3", DATA_PATH, REPORT_PATH, build_cases(), default_topology())


if __name__ == "__main__":
    raise SystemExit(main())
