import pytest

from cooldown_spec import parse_cooldown


def test_minutes():
    assert parse_cooldown("90m") == 5400


def test_compound():
    assert parse_cooldown("2m30s") == 150
    assert parse_cooldown("1h1m1s") == 3661


def test_whitespace():
    assert parse_cooldown(" 15m ") == 900


def test_missing_unit_is_invalid():
    with pytest.raises(ValueError):
        parse_cooldown("15")
    with pytest.raises(ValueError):
        parse_cooldown("1x")
    with pytest.raises(ValueError):
        parse_cooldown("")
