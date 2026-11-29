import pytest

from budget_spec import budget_seconds


def test_sum():
    assert budget_seconds(["1h", "30m"]) == 5400
    assert budget_seconds(["15s", "45s"]) == 60


def test_empty():
    assert budget_seconds([]) == 0


def test_invalid_member():
    with pytest.raises(ValueError):
        budget_seconds(["1h", "1x"])
