import pytest

from service import apply_discount


def test_discount():
    assert apply_discount(100, 10) == 90.0


def test_no_discount():
    assert apply_discount(50, 0) == 50.0


def test_full_discount():
    assert apply_discount(50, 100) == 0.0


def test_invalid_percent():
    with pytest.raises(ValueError):
        apply_discount(10, 101)
