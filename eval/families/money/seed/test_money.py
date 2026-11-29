from money import to_cents


def test_common_price():
    assert to_cents(19.99) == 1999


def test_float_addition_noise():
    assert to_cents(0.1 + 0.2) == 30


def test_half_up_rounding():
    assert to_cents(2.675) == 268


def test_zero():
    assert to_cents(0) == 0
