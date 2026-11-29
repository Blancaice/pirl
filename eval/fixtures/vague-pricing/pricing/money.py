"""Money conversion."""

from decimal import Decimal, ROUND_HALF_UP


def to_cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def half_up(cents) -> int:
    return int(Decimal(str(cents)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
