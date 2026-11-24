"""Public user API."""


def get_user(uid):
    return {"id": uid, "name": "user-%d" % uid}
