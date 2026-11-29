from discount import discount_cents


def test_basic():
    assert discount_cents("19.99", 10) == 1799


def test_no_discount_keeps_cents():
    assert discount_cents("1.005", 0) == 101


def test_half():
    assert discount_cents(100, 50) == 5000


def test_tiny_amount_rounds_half_up():
    assert discount_cents("0.05", 10) == 4
