from refund import refund_cents


def test_basic():
    assert refund_cents("19.99") == 1999


def test_half_up():
    assert refund_cents("0.005") == 1


def test_rounding_boundaries():
    assert refund_cents("1.005") == 101
    assert refund_cents("9.995") == 1000


def test_zero():
    assert refund_cents("0") == 0
