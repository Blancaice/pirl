"""Receipt rendering."""


def total_line(cents: int) -> str:
    return "Total: " + f"${cents / 100:.2f}"
