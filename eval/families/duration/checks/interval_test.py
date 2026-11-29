import pytest

from interval_spec import parse_interval


def test_positive():
    assert parse_interval("1m") == 60
    assert parse_interval("1h30m") == 5400


def test_zero_is_invalid():
    with pytest.raises(ValueError):
        parse_interval("0s")
    with pytest.raises(ValueError):
        parse_interval("0h0m")


def test_malformed_is_invalid():
    with pytest.raises(ValueError):
        parse_interval("")
    with pytest.raises(ValueError):
        parse_interval("abc")
