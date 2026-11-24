from models import Item
from store import add_item, describe


def test_title_field():
    item = Item("widget", 3)
    assert item.title == "widget"


def test_store_add_item_uses_title():
    item = add_item("gadget", 5)
    assert item.title == "gadget"


def test_describe_uses_title():
    assert describe(add_item("thing", 2)) == "thing ($2)"
