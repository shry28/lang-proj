from pricing import discount_price


def test_standard_discount():
    assert discount_price(100.0, 20.0) == 80.0


def test_over_discount_clamps_to_zero():
    assert discount_price(50.0, 150.0) == 0.0
