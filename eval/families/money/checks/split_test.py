import pytest

from split import split_cents


def test_remainder_goes_first():
    assert split_cents(100, 3) == [34, 33, 33]
    assert split_cents(7, 2) == [4, 3]


def test_even():
    assert split_cents(0, 4) == [0, 0, 0, 0]
    assert split_cents(5, 1) == [5]


def test_invalid_parts():
    with pytest.raises(ValueError):
        split_cents(10, 0)
