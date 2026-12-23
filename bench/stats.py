"""Small, dependency-free statistics used in the report.

Why each one is here:
  wilson_ci        95% range for a percentage (coverage, accuracy). Better than +/- 1.96*SE
                   for small samples and for values near 0% or 100%.
  mcnemar_exact    Are two providers' coverage really different? Both were asked the SAME
                   domains, so the fair test is a paired one: only the domains where exactly one
                   of the two found the company count (exact binomial version, fine for small n).
  bootstrap_median 95% range for a median response time by resampling (seeded, so the
                   numbers are identical on every run).
"""
from __future__ import annotations

import math
import random
from typing import Sequence

Z95 = 1.959963984540054


def wilson_ci(successes: int, n: int, z: float = Z95) -> tuple[float | None, float | None]:
    """Wilson score interval, returned as percentages (low, high)."""
    if n <= 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(100 * max(0.0, centre - half), 1), round(100 * min(1.0, centre + half), 1)


def mcnemar_exact(only_a: int, only_b: int) -> float | None:
    """Two-sided exact McNemar p-value from the discordant pairs.

    only_a = domains provider A found and B did not; only_b = the reverse.
    """
    n = only_a + only_b
    if n == 0:
        return None
    k = min(only_a, only_b)
    # P(X <= k) for X ~ Binomial(n, 0.5), doubled, capped at 1
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def _median(xs: Sequence[float]) -> float:
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def bootstrap_median_ci(values: Sequence[float], iterations: int = 2000, seed: int = 7
                        ) -> tuple[float | None, float | None]:
    """Percentile bootstrap 95% interval for the median."""
    vals = [float(v) for v in values if v is not None and v == v]
    if len(vals) < 2:
        return None, None
    rng = random.Random(seed)
    n = len(vals)
    meds = sorted(_median([vals[rng.randrange(n)] for _ in range(n)]) for _ in range(iterations))
    lo, hi = meds[int(0.025 * iterations)], meds[int(0.975 * iterations) - 1]
    return round(lo, 1), round(hi, 1)


def significance_label(p: float | None) -> str:
    if p is None:
        return "no difference to test"
    if p < 0.001:
        return "p < 0.001 (clear difference)"
    if p < 0.05:
        return f"p = {p:.3f} (significant)"
    return f"p = {p:.2f} (not significant - could be chance)"
