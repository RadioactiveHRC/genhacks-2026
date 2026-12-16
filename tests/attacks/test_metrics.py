import pytest

from eval.metrics import median, percentile, precision_recall_f1, rate, wilson


def test_wilson_known_values() -> None:
    lo, hi = wilson(8, 10)
    assert lo == pytest.approx(0.4902, abs=1e-3) and hi == pytest.approx(0.9433, abs=1e-3)
    lo, hi = wilson(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-3)
    lo, hi = wilson(24, 24)
    assert hi == 1.0 and lo == pytest.approx(0.8620, abs=1e-3)
    assert wilson(0, 0) == (0.0, 1.0)


def test_prf_and_helpers() -> None:
    assert precision_recall_f1(8, 2, 2) == pytest.approx((0.8, 0.8, 0.8))
    assert precision_recall_f1(0, 0, 0) == (None, None, None)
    assert rate(1, 4) == 0.25 and rate(0, 0) is None
    assert median([1, 3, 2]) == 2 and percentile([1, 2, 3, 4], 100) == 4 and median([]) is None
