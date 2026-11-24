import pytest

from paging import paginate

ITEMS = list(range(10))


def test_first_page():
    assert paginate(ITEMS, 1, 3) == [0, 1, 2]


def test_last_partial_page():
    assert paginate(ITEMS, 4, 3) == [9]


def test_out_of_range():
    assert paginate(ITEMS, 99, 3) == []


def test_page_must_be_positive():
    with pytest.raises(ValueError):
        paginate(ITEMS, 0, 3)


def test_does_not_mutate():
    items = list(range(4))
    paginate(items, 1, 2)
    assert items == [0, 1, 2, 3]
