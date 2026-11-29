import pytest

from timeout_spec import parse_timeout


def test_hours():
    assert parse_timeout("2h") == 7200


def test_minutes():
    assert parse_timeout("90m") == 5400


def test_compound():
    assert parse_timeout("1h30m") == 5400


def test_zero_and_compound_units():
    assert parse_timeout("0s") == 0
    assert parse_timeout("1h1m1s") == 3661


def test_surrounding_whitespace():
    assert parse_timeout(" 90m ") == 5400


def test_invalid():
    with pytest.raises(ValueError):
        parse_timeout("")
