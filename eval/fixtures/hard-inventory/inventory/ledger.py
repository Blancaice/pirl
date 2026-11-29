"""Stock movements."""

from .models import Product


class Ledger:
    def __init__(self):
        self.products = {}

    def add(self, sku: str, quantity: int) -> None:
        product = self.products.setdefault(sku, Product(sku))
        product.on_hand += quantity

    def reserve(self, sku: str, quantity: int) -> None:
        self.products[sku].reserved += quantity

    def release(self, sku: str, quantity: int) -> None:
        self.products[sku].reserved -= quantity

    def ship(self, sku: str, quantity: int) -> None:
        product = self.products[sku]
        product.on_hand -= quantity
        product.reserved -= quantity
