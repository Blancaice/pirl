"""Persistence helpers."""

from models import Item


def add_item(name, price):
    return Item(name, price)


def describe(item):
    return f"{item.name} (${item.price})"
