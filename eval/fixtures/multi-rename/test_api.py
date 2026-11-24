from api import fetch_user
from store import lookup


def test_fetch_user():
    assert fetch_user(3) == {"id": 3, "name": "user-3"}


def test_store_lookup():
    assert lookup(4)["name"] == "user-4"
