"""Small helpers."""

import re


def paginate(items: list, page: int, size: int = 20) -> list:
    """Return page ``page`` (1-based) of ``items``."""
    if page < 1 or size < 1:
        raise ValueError("page and size must be at least 1")
    start = (page - 1) * size
    return items[start : start + size]


def slugify(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", text.lower())
    return text.strip("-")
