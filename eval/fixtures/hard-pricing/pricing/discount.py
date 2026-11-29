"""Volume discount tiers."""

from decimal import Decimal, ROUND_HALF_UP

TIERS = ((10000, 20), (5000, 10), (2000, 5))


def discount_percent(subtotal_cents: int) -> int:
    for threshold, percent in TIERS:
        if subtotal_cents > threshold:
            return percent
    return 0


def discount_cents(subtotal_cents: int) -> int:
    percent = discount_percent(subtotal_cents)
    value = Decimal(subtotal_cents) * Decimal(percent) / 100
    return int(value)
