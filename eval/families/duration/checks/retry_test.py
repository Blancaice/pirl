import pytest

from retry_delay import parse_delay


def test_seconds():
    assert parse_delay("30s") == 30


def test_minutes():
    assert parse_delay("2m") == 120


def test_compound():
    assert parse_delay("1h1m1s") == 3661


def test_zero_and_whitespace():
    assert parse_delay("0s") == 0
    assert parse_delay(" 2m ") == 120


def test_invalid():
    with pytest.raises(ValueError):
        parse_delay("nope")
