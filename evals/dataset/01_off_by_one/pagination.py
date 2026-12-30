def paginate(items: list[int], page: int, page_size: int) -> list[int]:
    """Return 1-indexed page of items."""
    start = page * page_size
    end = start + page_size
    return items[start:end]
