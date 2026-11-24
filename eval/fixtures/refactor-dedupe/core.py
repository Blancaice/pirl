"""Naming helpers (one duplicated implementation)."""


def normalize_name(value: str) -> str:
    return value.strip().lower().replace(" ", "-")


def normalize_tag(value: str) -> str:
    return value.strip().lower().replace(" ", "-")
