"""Reference: join slugified parts, dropping empties."""

import re


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def campaign_slug(parts) -> str:
    return "-".join(part for part in (_slug(item) for item in parts) if part)
