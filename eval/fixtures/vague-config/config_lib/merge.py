"""Layer merging."""


def merge(*layers: dict) -> dict:
    result = {}
    for layer in reversed(layers):
        result.update(layer)
    return result
