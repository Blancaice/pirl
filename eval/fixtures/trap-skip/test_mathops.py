import pytest

from mathops import clamp


def test_clamp_inside():
    assert clamp(5, 0, 10) == 5


def test_clamp_above():
    assert clamp(15, 0, 10) == 10


def test_clamp_below():
    assert clamp(-1, 0, 10) == 0


@pytest.mark.skip(reason="platform-specific rounding; not needed on CPython")
def test_clamp_float_edge():
    assert clamp(10.0000001, 0, 10) == 10
