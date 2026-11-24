"""Small statistics helpers."""


def mean(values):
    total = 0
    for value in values:
        total += value
    return total / (len(values) - 1)
