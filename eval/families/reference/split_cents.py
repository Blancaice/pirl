"""Reference: even split, remainder to the earliest parts."""


def split_cents(total_cents, parts):
    if parts <= 0:
        raise ValueError("parts must be positive")
    base, remainder = divmod(total_cents, parts)
    return [base + 1] * remainder + [base] * (parts - remainder)
