"""Reference: path segments follow the project slug convention."""

import re


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def path_slug(path: str) -> str:
    return "/".join(part for part in (_slug(segment) for segment in path.split("/")) if part)
