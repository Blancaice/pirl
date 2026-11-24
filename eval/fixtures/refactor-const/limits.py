"""Retry limits (magic numbers duplicated)."""


def max_attempts():
    return 3


def is_exhausted(attempts):
    return attempts >= 3


def backoff(attempt):
    return min(2 ** attempt, 3)
