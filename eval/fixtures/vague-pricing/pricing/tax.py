"""Sales tax."""

from decimal import Decimal


def tax_cents(taxable_cents: int, rate_percent: float) -> int:
    value = Decimal(taxable_cents) * Decimal(str(rate_percent)) / 100
    return int(value)
