"""Point geometry (dicts)."""


def make_point(x, y):
    return {"x": x, "y": y}


def distance(a, b):
    return ((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5
