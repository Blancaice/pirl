from bsearch import binary_search


def test_finds_last_element():
    assert binary_search([1, 3, 5], 5) == 2


def test_finds_first_element():
    assert binary_search([1, 3, 5], 1) == 0


def test_single_element():
    assert binary_search([7], 7) == 0


def test_missing():
    assert binary_search([1, 3, 5], 4) == -1
