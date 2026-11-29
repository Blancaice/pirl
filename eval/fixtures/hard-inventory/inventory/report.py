"""Reporting helpers."""


def low_stock(ledger, threshold: int):
    return sorted(
        sku for sku, product in ledger.products.items() if product.available < threshold
    )


def total_units(ledger) -> int:
    return sum(product.on_hand for product in ledger.products.values())
