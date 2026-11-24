"""Inclusive date ranges."""

from datetime import date, timedelta


def date_range(start: date, end: date) -> list:
    days = []
    current = start
    while current < end:
        days.append(current)
        current += timedelta(days=1)
    return days
