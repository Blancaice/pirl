"""Reference: half-up tax in cents."""

from decimal import Decimal, ROUND_HALF_UP


def tax_cents(amount, rate) -> int:
    value = Decimal(str(amount)) * Decimal(str(rate))
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
