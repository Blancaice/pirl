"""Quote assembly."""

from .money import to_cents
from .discount import discount_cents
from .tax import tax_cents


def quote(prices, tax_rate_percent: float) -> dict:
    subtotal = sum(to_cents(price) for price in prices)
    discount = discount_cents(subtotal)
    tax = tax_cents(subtotal, tax_rate_percent)
    total = subtotal - discount + tax
    return {"subtotal": subtotal, "discount": discount, "tax": tax, "total": total}
