from datetime import date

from daterange import date_range


def test_inclusive_range():
    assert date_range(date(2024, 1, 1), date(2024, 1, 3)) == [
        date(2024, 1, 1),
        date(2024, 1, 2),
        date(2024, 1, 3),
    ]


def test_single_day():
    assert date_range(date(2024, 1, 1), date(2024, 1, 1)) == [date(2024, 1, 1)]


def test_reversed_range_is_empty():
    assert date_range(date(2024, 1, 3), date(2024, 1, 1)) == []
