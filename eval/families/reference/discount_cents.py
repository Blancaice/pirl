"""Reference: half-up discount in cents."""

from decimal import Decimal, ROUND_HALF_UP


def _cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def discount_cents(amount, percent) -> int:
    cents = _cents(amount)
    off = (Decimal(cents) * Decimal(str(percent)) / 100).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return cents - int(off)
