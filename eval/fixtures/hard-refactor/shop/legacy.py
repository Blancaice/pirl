"""Legacy formatting helpers."""


def format_price(cents: int) -> str:
    return f"${cents / 100:.2f}"


def label(item: str, cents: int) -> str:
    return f"{item}: {format_price(cents)}"
