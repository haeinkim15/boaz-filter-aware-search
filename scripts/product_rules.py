"""Shared rules for product data exported by preprocessing and used by the API."""

POSTGRES_INT_MAX = 2**31 - 1
ROOT_CATEGORY = "Sports & Outdoors"


def category_from_path(path: list[str]) -> str:
    if path[0] == ROOT_CATEGORY and len(path) > 1:
        path = path[1:]
    return path[min(1, len(path) - 1)]
