"""Reference: sum of compact durations."""

import re

_COMPONENT = re.compile(r"(\d+)([hms])")
_UNITS = {"h": 3600, "m": 60, "s": 1}


def _parse(text: str) -> int:
    text = text.strip()
    if not text:
        raise ValueError("empty duration")
    total = 0
    position = 0
    while position < len(text):
        match = _COMPONENT.match(text, position)
        if match is None:
            raise ValueError(f"invalid duration: {text!r}")
        total += int(match.group(1)) * _UNITS[match.group(2)]
        position = match.end()
    return total


def budget_seconds(parts) -> int:
    return sum(_parse(item) for item in parts)
