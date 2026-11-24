from billing import total


def test_total():
    assert total([2, 3]) == 5


def test_empty_total():
    assert total([]) == 0


def test_floats():
    assert total([1.5, 2.5]) == 4.0
