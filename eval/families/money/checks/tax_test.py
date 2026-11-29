from tax import tax_cents


def test_basic():
    assert tax_cents(100, 7.25) == 725


def test_half_up():
    assert tax_cents("1.005", 100) == 101


def test_decimal_amount():
    assert tax_cents("19.99", 8.25) == 165


def test_zero_rate():
    assert tax_cents(0, 7) == 0
    assert tax_cents("12.34", 0) == 0
