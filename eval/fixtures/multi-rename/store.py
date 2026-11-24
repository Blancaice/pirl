"""Storage facade."""

from api import get_user


def lookup(uid):
    return get_user(uid)
