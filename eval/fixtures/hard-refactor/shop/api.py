"""API price formatting."""

from .legacy import format_price


def price_tag(cents: int) -> str:
    return format_price(cents)
