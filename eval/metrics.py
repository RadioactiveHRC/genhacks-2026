"""Small statistics helpers for the benchmark (no numpy needed)."""

from __future__ import annotations

import math
from typing import Optional, Sequence


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 95% confidence interval for k successes out of n.

    Better than the plain "p +/- 1.96*sqrt(pq/n)" interval when n is small or p is
    near 0 or 1, which is exactly our situation (e.g. 24 of 24 attacks caught).
    """
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def rate(k: int, n: int) -> Optional[float]:
    """k/n, or None when n is 0 (so the report says "not measured", not "0%")."""
    return None if n == 0 else k / n


def precision_recall_f1(tp: int, fp: int, fn: int) -> tuple[Optional[float], Optional[float], Optional[float]]:
    precision = rate(tp, tp + fp)
    recall = rate(tp, tp + fn)
    if precision is None or recall is None or precision + recall == 0:
        return precision, recall, None if precision is None or recall is None else 0.0
    return precision, recall, 2 * precision * recall / (precision + recall)


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Linear-interpolated percentile, q in [0, 100]."""
    if not values:
        return None
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def median(values: Sequence[float]) -> Optional[float]:
    return percentile(values, 50)
