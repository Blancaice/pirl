from invoice import invoice_cents


def test_total():
    assert invoice_cents(["19.99", "0.01"]) == 2000


def test_half_up():
    assert invoice_cents(["2.675"]) == 268


def test_rounding_boundaries():
    assert invoice_cents(["1.005", "9.995", "0.004"]) == 1101


def test_empty():
    assert invoice_cents([]) == 0
