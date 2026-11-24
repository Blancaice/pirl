import pytest

from stats import mean


def test_mean_of_numbers():
    assert mean([1, 2, 3]) == 2.0


def test_mean_of_one_value():
    assert mean([5]) == 5.0


def test_mean_of_mixed_signs():
    assert mean([-2, 2]) == 0.0


def test_mean_accepts_floats():
    assert mean([0.5, 1.5]) == 1.0


def test_mean_of_empty_raises():
    with pytest.raises(ZeroDivisionError):
        mean([])
