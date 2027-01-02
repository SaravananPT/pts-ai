"""The ablation cases are frozen, and the second look really gets different evidence."""

from __future__ import annotations

from opspilot_ai.evaluation.ablation import DATA, PagedTelemetry, build_cases, mcnemar, render


def test_committed_cases_are_reproducible() -> None:
    assert len(build_cases()) == 54
    assert (DATA / "cases.jsonl").read_text() == render()


async def test_second_read_returns_the_older_logs_only_where_they_exist() -> None:
    case, older = build_cases()[0]
    tel = PagedTelemetry(case, older)
    for service in case.signals:
        first = await tel.fetch_logs(service, 10)
        second = await tel.fetch_logs(service, 10)
        assert (second != first) == (service in older)


def test_mcnemar_matches_known_values() -> None:
    r = mcnemar([True] * 5 + [False], [False] * 5 + [False])
    assert (r["only_a"], r["only_b"], r["p"]) == (5, 0, 0.0625)
