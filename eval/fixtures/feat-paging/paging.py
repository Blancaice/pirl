"""Pagination helpers."""


def page_count(items, size):
    if size <= 0:
        raise ValueError("size must be positive")
    return (len(items) + size - 1) // size
