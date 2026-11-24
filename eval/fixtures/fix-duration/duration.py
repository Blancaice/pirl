"""Parse compact duration strings."""

import re


def parse_duration(text: str) -> int:
    match = re.fullmatch(r"(\d+)h", text.strip())
    if match is None:
        raise ValueError(f"invalid duration: {text!r}")
    return int(match.group(1)) * 3600
