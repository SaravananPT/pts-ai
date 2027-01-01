"""Statistical evaluators used by the benchmark reports (Phase 15).

Pure functions, no dependencies, unit-tested against hand-computed values.

* :func:`wilson_interval` — 95% confidence interval for a binomial proportion.
  Chosen over the normal (Wald) interval because our denominators are small
  (17 healthy cases, ~37 fault cases) and rates near 0% or 100% are common, where
  Wald collapses to a zero-width interval. Formula, with z = 1.96, p̂ = k/n::

      centre = (p̂ + z²/2n) / (1 + z²/n)
      half   = z·sqrt(p̂(1-p̂)/n + z²/4n²) / (1 + z²/n)

* :func:`expected_calibration_error` — ECE over equal-width confidence bins::

      ECE = Σ_b (|B_b| / N) · |acc(B_b) - conf(B_b)|

  0 = perfectly calibrated. Only meaningful over cells that produced a
  confidence (answered cells).

* :func:`brier_score` — mean squared error of confidence vs outcome::

      Brier = (1/N) Σ (c_i - y_i)²,  y_i ∈ {0, 1}

  Lower is better; it rewards both calibration and discrimination.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

Z_95 = 1.96


def wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval (lower, upper) for ``successes``/``n``. (0, 0) if n == 0."""
    if n <= 0:
        return 0.0, 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def expected_calibration_error(
    confidences: Sequence[float], correct: Sequence[bool], bins: int = 10
) -> float:
    """ECE with ``bins`` equal-width bins on [0, 1]. 0.0 for empty input."""
    if len(confidences) != len(correct):
        raise ValueError("confidences and correct must have equal length")
    n = len(confidences)
    if n == 0:
        return 0.0
    totals = [0] * bins
    conf_sum = [0.0] * bins
    acc_sum = [0] * bins
    for c, y in zip(confidences, correct, strict=True):
        b = min(int(c * bins), bins - 1)  # c == 1.0 falls in the top bin
        totals[b] += 1
        conf_sum[b] += c
        acc_sum[b] += int(y)
    return sum(
        (totals[b] / n) * abs(acc_sum[b] / totals[b] - conf_sum[b] / totals[b])
        for b in range(bins)
        if totals[b]
    )


def brier_score(confidences: Sequence[float], correct: Sequence[bool]) -> float:
    """Mean squared error between confidence and the 0/1 outcome. 0.0 for empty input."""
    if len(confidences) != len(correct):
        raise ValueError("confidences and correct must have equal length")
    if not confidences:
        return 0.0
    return sum((c - int(y)) ** 2 for c, y in zip(confidences, correct, strict=True)) / len(
        confidences
    )
