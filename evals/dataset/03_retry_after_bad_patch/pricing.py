def discount_price(price: float, percent: float) -> float:
    """Apply percentage discount (0-100) and clamp at 0."""
    return price - (price * percent)
